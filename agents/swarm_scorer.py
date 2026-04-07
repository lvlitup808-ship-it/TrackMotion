# agents/swarm_scorer.py

# ─────────────────────────────────────────────────────────────────
# Swarm Scorer — MiroShark Integration
# Takes candidate clips from ingestion, runs them through MiroShark
# simulation, returns approved clips with winning captions.
# ─────────────────────────────────────────────────────────────────

import os
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import requests
from dotenv import load_dotenv
from db.client import get_supabase
from utils.logger import Logger

load_dotenv()

MIROSHARK_URL      = os.getenv("MIROSHARK_URL", "http://localhost:5001")
APPROVAL_THRESHOLD = int(os.getenv("SWARM_APPROVAL_THRESHOLD", 60))
MAX_CONCURRENCY    = int(os.getenv("SWARM_MAX_CONCURRENCY", 3))
OUTPUTS_PATH       = Path(os.getenv("OUTPUTS_PATH", "./workspace/agent_outputs"))
ARCHETYPES_PATH    = Path("./config/archetypes.json")

log      = Logger("SWARM_SCORER")
supabase = get_supabase()


def _load_archetypes() -> dict:
    """Load persona archetypes from config if available."""
    try:
        if ARCHETYPES_PATH.exists():
            with open(ARCHETYPES_PATH) as f:
                data = json.load(f)
            log.debug(f"Loaded {len(data.get('archetypes', []))} archetypes from config")
            return data
    except Exception as e:
        log.warn(f"Could not load archetypes: {e}")
    return {}


ARCHETYPES = _load_archetypes()


# ─────────────────────────────────────────────────────────────────
# MIROSHARK CLIENT
# Wraps the MiroShark REST API at :5001
# Verify actual endpoint paths by checking your live MiroShark
# network tab before first run.
# ─────────────────────────────────────────────────────────────────

def _make_session() -> requests.Session:
    """Session with connection pooling and automatic retry on transient errors."""
    session = requests.Session()
    session.headers.update({"Content-Type": "application/json"})
    retry = Retry(
        total=4,
        backoff_factor=1,           # waits 1s, 2s, 4s, 8s
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=20)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class MiroSharkClient:

    def __init__(self, base_url: str):
        self.base    = base_url
        self.session = _make_session()

    def health_check(self) -> bool:
        """Confirm MiroShark backend is live before running."""
        try:
            r = self.session.get(f"{self.base}/api/health", timeout=5)
            return r.status_code == 200
        except requests.exceptions.ConnectionError:
            return False

    def upload_document(self, clip: dict) -> str:
        """
        Upload clip transcript as a document.
        MiroShark builds a Neo4j knowledge graph from this.
        Returns document_id.
        """
        payload = {
            "content": self._build_document_content(clip),
            "title":   f"clip_{clip['clip_id']}_{clip['streamer_name']}",
            "metadata": {
                "source":        clip.get("source", "twitch"),
                "streamer":      clip["streamer_name"],
                "clip_duration": clip.get("duration"),
                "twitch_views":  clip.get("twitch_views", 0),
            },
        }

        log.info(f"Uploading document for clip {clip['clip_id']}")

        for endpoint in ["/api/documents/upload", "/api/upload", "/api/document"]:
            try:
                r = self.session.post(f"{self.base}{endpoint}", json=payload, timeout=30)
                if r.status_code in [200, 201]:
                    data   = r.json()
                    doc_id = (
                        data.get("id") or
                        data.get("document_id") or
                        data.get("data", {}).get("id")
                    )
                    log.info(f"Document uploaded: {doc_id}")
                    return doc_id
            except Exception:
                continue

        raise RuntimeError(
            f"Failed to upload document to MiroShark for clip {clip['clip_id']}"
        )

    def create_simulation(self, doc_id: str, clip: dict) -> str:
        """
        Create a simulation run with streaming fan personas.
        Includes archetype context from config/archetypes.json if available.
        Returns simulation_id.
        """
        archetype_summary = ""
        if ARCHETYPES.get("archetypes"):
            archetype_summary = " ".join(
                f"{a['name']} ({int(a['weight']*100)}%): {a['description']}"
                for a in ARCHETYPES["archetypes"]
            )

        payload = {
            "document_id": doc_id,
            "agent_count": 50,
            "simulation_config": {
                "persona_context": (
                    "TikTok and Twitch streaming audience. "
                    "These are people who follow streamers on social media, "
                    "watch clips on TikTok, and engage with gaming/streaming content. "
                    "They range from hardcore fans to casual viewers who only "
                    "know a streamer from viral clips. "
                    + archetype_summary
                ),
                "platform":      "social_media",
                "topic_type":    "viral_clip_analysis",
                "streamer_name": clip["streamer_name"],
            },
        }

        log.info(f"Creating simulation for doc {doc_id}")

        for endpoint in [
            "/api/simulations/create",
            "/api/simulation/create",
            "/api/simulate",
        ]:
            try:
                r = self.session.post(f"{self.base}{endpoint}", json=payload, timeout=30)
                if r.status_code in [200, 201]:
                    data   = r.json()
                    sim_id = (
                        data.get("id") or
                        data.get("simulation_id") or
                        data.get("data", {}).get("id")
                    )
                    log.info(f"Simulation created: {sim_id}")
                    return sim_id
            except Exception:
                continue

        raise RuntimeError(f"Failed to create simulation for doc {doc_id}")

    def start_simulation(self, sim_id: str) -> bool:
        """Kick off the CAMEL-AI simulation rounds."""
        for endpoint in [
            f"/api/simulations/{sim_id}/start",
            f"/api/simulation/{sim_id}/start",
            f"/api/simulate/{sim_id}/run",
        ]:
            try:
                r = self.session.post(f"{self.base}{endpoint}", timeout=15)
                if r.status_code in [200, 201, 202]:
                    log.info(f"Simulation {sim_id} started")
                    return True
            except Exception:
                continue
        return False

    def poll_until_complete(self, sim_id: str, timeout_seconds: int = 300) -> bool:
        """
        Poll simulation status until complete or timeout.
        Uses gradual backoff: 10s → 15s → 20s → capped at 30s.
        MiroShark simulation of 50 agents typically takes 2-5 min.
        """
        start         = time.time()
        poll_interval = 10
        max_interval  = 30

        log.info(f"Polling simulation {sim_id} (timeout: {timeout_seconds}s)")

        while time.time() - start < timeout_seconds:
            for endpoint in [
                f"/api/simulations/{sim_id}/status",
                f"/api/simulation/{sim_id}",
                f"/api/simulate/{sim_id}/status",
            ]:
                try:
                    r = self.session.get(f"{self.base}{endpoint}", timeout=10)
                    if r.status_code == 200:
                        data   = r.json()
                        status = (
                            data.get("status") or
                            data.get("data", {}).get("status") or
                            "unknown"
                        )
                        log.info(f"Simulation {sim_id} status: {status}")

                        if status in ["complete", "completed", "done", "finished"]:
                            return True
                        if status in ["failed", "error", "cancelled"]:
                            log.error(f"Simulation {sim_id} failed: {status}")
                            return False
                        break  # Status found — back off and re-poll
                except Exception:
                    continue

            time.sleep(poll_interval)
            poll_interval = min(poll_interval + 5, max_interval)

        log.error(f"Simulation {sim_id} timed out after {timeout_seconds}s")
        return False

    def get_report(self, sim_id: str) -> dict:
        """
        Fetch the final simulation report.
        MiroShark's ReportAgent analyzes sentiment + opinion dynamics.
        """
        for endpoint in [
            f"/api/simulations/{sim_id}/report",
            f"/api/simulation/{sim_id}/report",
            f"/api/reports/{sim_id}",
        ]:
            try:
                r = self.session.get(f"{self.base}{endpoint}", timeout=30)
                if r.status_code == 200:
                    data = r.json()
                    log.info(f"Report fetched for simulation {sim_id}")
                    return data
            except Exception:
                continue

        raise RuntimeError(f"Failed to fetch report for simulation {sim_id}")

    def _build_document_content(self, clip: dict) -> str:
        """
        Format clip data as a document for MiroShark to analyze.
        The richer this content, the better the simulation personas react.
        """
        parts = [
            f"STREAMER: {clip['streamer_name']}",
            f"CLIP TITLE: {clip.get('title', 'Untitled Clip')}",
            f"DURATION: {clip.get('duration', 'unknown')} seconds",
            f"PLATFORM: {clip.get('source', 'Twitch')}",
            f"TWITCH VIEWS: {clip.get('twitch_views', 0):,}",
            "",
            "TRANSCRIPT:",
            clip.get("transcript", clip.get("reason", "No transcript available")),
            "",
            "CONTEXT:",
            clip.get("context", "Clip from a live stream. Viewer reaction moment."),
            "",
            "SUGGESTED INITIAL CAPTION:",
            clip.get("suggested_caption", ""),
        ]
        return "\n".join(parts)


# ─────────────────────────────────────────────────────────────────
# REPORT PARSER
# Reads MiroShark's simulation report and extracts:
# - Approval vote (POST or SKIP)
# - Score 0-100
# - Winning caption
# - Key reactions to store in Neo4j pattern memory
# ─────────────────────────────────────────────────────────────────

class ReportParser:

    def parse(self, report: dict, clip: dict) -> dict:
        """
        Parse MiroShark report into structured scoring result.
        Handles multiple report format variations from MiroShark.
        """
        try:
            sentiment  = self._extract_sentiment(report)
            engagement = self._extract_engagement_signals(report)
            reactions  = self._extract_reactions(report)
            caption    = self._extract_best_caption(report, clip)

            score    = self._calculate_score(sentiment, engagement)
            approved = score >= APPROVAL_THRESHOLD  # uses env var, not hardcoded

            result = {
                "approved":           approved,
                "score":              score,
                "winning_caption":    caption,
                "sentiment":          sentiment,
                "engagement_signals": engagement,
                "top_reactions":      reactions[:5],
                "raw_report_id":      report.get("id") or report.get("simulation_id"),
            }

            log.info(
                f"Clip {clip['clip_id']} scored {score}/100 "
                f"(threshold: {APPROVAL_THRESHOLD}) — "
                f"{'APPROVED' if approved else 'REJECTED'}"
            )
            return result

        except Exception as e:
            log.error(f"Report parsing failed for {clip['clip_id']}: {e}")
            return {
                "approved":        False,
                "score":           0,
                "winning_caption": clip.get("suggested_caption", ""),
                "error":           str(e),
            }

    def _extract_sentiment(self, report: dict) -> dict:
        """Pull sentiment scores — handles multiple nested structures."""
        candidates = [
            report.get("sentiment"),
            report.get("analysis", {}).get("sentiment"),
            report.get("report", {}).get("sentiment"),
            report.get("data", {}).get("sentiment"),
        ]
        for s in candidates:
            if s and isinstance(s, dict):
                return s

        return {
            "positive": report.get("positive_ratio", 0),
            "negative": report.get("negative_ratio", 0),
            "neutral":  report.get("neutral_ratio", 0),
            "overall":  report.get("overall_sentiment", "neutral"),
        }

    def _extract_engagement_signals(self, report: dict) -> dict:
        """Extract engagement metrics from simulation."""
        base = (
            report.get("engagement") or
            report.get("analysis", {}).get("engagement") or
            report.get("report", {}).get("engagement") or
            {}
        )
        return {
            "viral_potential":   base.get("viral_potential", 0),
            "share_intent":      base.get("share_intent", 0),
            "discussion_volume": base.get("discussion_volume", 0),
            "opinion_shift":     base.get("opinion_shift", 0),
        }

    def _extract_reactions(self, report: dict) -> list:
        """Pull individual agent reactions/posts from simulation."""
        for key in [
            "posts", "agent_posts", "reactions",
            "simulation_posts", "data.posts", "report.posts",
        ]:
            obj = report
            for k in key.split("."):
                obj = obj.get(k, {}) if isinstance(obj, dict) else {}
            if isinstance(obj, list) and obj:
                return [
                    r.get("content") or r.get("text") or r.get("message", "")
                    for r in obj[:20]
                    if isinstance(r, dict)
                ]
        return []

    def _extract_best_caption(self, report: dict, clip: dict) -> str:
        """
        Find the most-engaged post to use as caption (10-120 chars).
        Falls back to clip's original suggested caption.
        """
        reactions = self._extract_reactions(report)
        if reactions:
            short = [r for r in reactions if 10 < len(r) < 120]
            if short:
                return short[0]

        for key in [
            "suggested_caption", "top_caption",
            "best_post", "analysis.recommended_caption",
        ]:
            obj = report
            for k in key.split("."):
                obj = obj.get(k) if isinstance(obj, dict) else None
                if obj is None:
                    break
            if isinstance(obj, str) and obj:
                return obj

        return clip.get("suggested_caption", "")

    def _calculate_score(self, sentiment: dict, engagement: dict) -> int:
        """
        Weighted score from sentiment + engagement signals.
        0-100 scale. Approval threshold set via SWARM_APPROVAL_THRESHOLD.

        Weights (from config/archetypes.json if present, else defaults):
          viral_potential   35%
          positive_sentiment 30%
          share_intent      20%
          discussion_volume 10%
          negativity_penalty 5%
        """
        weights = ARCHETYPES.get("scoring_weights", {})

        pos     = float(sentiment.get("positive", 0))
        neg     = float(sentiment.get("negative", 0))
        viral   = float(engagement.get("viral_potential", 0))
        share   = float(engagement.get("share_intent", 0))
        discuss = float(engagement.get("discussion_volume", 0))

        # Normalize 0-1 → 0-100
        if pos <= 1.0:
            pos     *= 100
            neg     *= 100
            viral   *= 100
            share   *= 100
            discuss *= 100

        score = (
            (pos     * weights.get("positive_sentiment", 0.30)) +
            (viral   * weights.get("viral_potential",    0.35)) +
            (share   * weights.get("share_intent",       0.20)) +
            (discuss * weights.get("discussion_volume",  0.10)) +
            max(0, (50 - neg) * weights.get("negativity_penalty", 0.05))
        )

        return min(100, max(0, int(score)))


# ─────────────────────────────────────────────────────────────────
# SWARM SCORER — MAIN CLASS
# Orchestrates the full MiroShark flow per candidate clip.
# Clips are scored in parallel up to MAX_CONCURRENCY at a time.
# ─────────────────────────────────────────────────────────────────

class SwarmScorerAgent:

    def __init__(self):
        self.miroshark = MiroSharkClient(MIROSHARK_URL)
        self.parser    = ReportParser()

    def run(self, candidates: dict) -> dict:
        """
        Main entry point. Called by Orchestrator.
        Input:  candidates dict {"clips": [...]} from IngestionAgent
        Output: scores dict with approved/rejected + captions
        """
        clips = candidates.get("clips", [])
        log.info(
            f"Starting swarm scoring for {len(clips)} candidates "
            f"(concurrency: {MAX_CONCURRENCY}, threshold: {APPROVAL_THRESHOLD})"
        )

        if not self.miroshark.health_check():
            log.error(
                f"MiroShark not reachable at {MIROSHARK_URL}. "
                "Is it running? (cd MiroShark && npm run dev)"
            )
            return self._empty_result(clips)

        t_start = time.time()
        results = self._score_parallel(clips)
        elapsed = round(time.time() - t_start, 1)

        approved_count = sum(1 for r in results if r.get("approved"))
        log.info(
            f"Swarm scoring complete in {elapsed}s: "
            f"{approved_count}/{len(results)} approved"
        )

        output = {
            "clips":      results,
            "total":      len(results),
            "approved":   approved_count,
            "rejected":   len(results) - approved_count,
            "elapsed_s":  elapsed,
            "scored_at":  time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

        self._save_scores_to_db(results)
        return output

    def _score_parallel(self, clips: list) -> list:
        """
        Score clips concurrently using a thread pool.
        Results returned in original clip order.
        """
        results = [None] * len(clips)

        with ThreadPoolExecutor(max_workers=MAX_CONCURRENCY) as pool:
            future_to_idx = {
                pool.submit(self._score_single_clip, clip): i
                for i, clip in enumerate(clips)
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                try:
                    results[idx] = future.result()
                except Exception as e:
                    log.error(f"Unexpected error for clip index {idx}: {e}")
                    results[idx] = {
                        **clips[idx],
                        "approved":        False,
                        "score":           0,
                        "winning_caption": clips[idx].get("suggested_caption", ""),
                    }

        return results

    def _score_single_clip(self, clip: dict) -> dict:
        """
        Full MiroShark pipeline for one clip:
        upload → create simulation → start → poll → report → parse → score
        """
        clip_id = clip.get("clip_id", "unknown")
        t_start = time.time()
        log.info(f"Scoring clip: {clip_id} ({clip.get('streamer_name')})")

        base_result = {
            **clip,
            "approved":        False,
            "score":           0,
            "winning_caption": clip.get("suggested_caption", ""),
        }

        try:
            doc_id = self.miroshark.upload_document(clip)
            sim_id = self.miroshark.create_simulation(doc_id, clip)

            if not self.miroshark.start_simulation(sim_id):
                log.error(f"Could not start simulation for {clip_id}")
                return base_result

            if not self.miroshark.poll_until_complete(sim_id, timeout_seconds=300):
                return base_result

            report  = self.miroshark.get_report(sim_id)
            scoring = self.parser.parse(report, clip)
            elapsed = round(time.time() - t_start, 1)

            log.info(f"Clip {clip_id} finished in {elapsed}s")

            return {
                **clip,
                **scoring,
                "miroshark_sim_id":   sim_id,
                "miroshark_doc_id":   doc_id,
                "scoring_elapsed_s":  elapsed,
            }

        except Exception as e:
            log.error(f"Swarm scoring failed for {clip_id}: {e}")
            return base_result

    def _save_scores_to_db(self, results: list):
        """Persist swarm scores to Supabase via upsert (safe if record exists or not)."""
        for result in results:
            try:
                supabase.table("clip_candidates").upsert({
                    "clip_id":           result["clip_id"],
                    "streamer_name":     result.get("streamer_name", ""),
                    "status":            "approved" if result.get("approved") else "rejected",
                    "swarm_score":       result.get("score", 0),
                    "winning_caption":   result.get("winning_caption", ""),
                    "miroshark_sim_id":  result.get("miroshark_sim_id"),
                    "miroshark_doc_id":  result.get("miroshark_doc_id"),
                    "scoring_elapsed_s": result.get("scoring_elapsed_s"),
                    "sentiment":         json.dumps(result.get("sentiment", {})),
                    "engagement_signals": json.dumps(result.get("engagement_signals", {})),
                    "top_reactions":     json.dumps(result.get("top_reactions", [])),
                    "scored_at":         time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }, on_conflict="clip_id").execute()
            except Exception as e:
                log.error(f"DB save failed for {result.get('clip_id')}: {e}")

    def _empty_result(self, clips: list) -> dict:
        """Return empty result when MiroShark is unreachable."""
        return {
            "clips":    [{**c, "approved": False, "score": 0} for c in clips],
            "total":    len(clips),
            "approved": 0,
            "rejected": len(clips),
            "error":    "MiroShark unreachable",
        }

    def validate_output(self, output: dict) -> bool:
        """Called by orchestrator to confirm output is usable."""
        return (
            isinstance(output, dict) and
            "clips" in output and
            isinstance(output["clips"], list)
        )

    def log_status(self):
        """Called by orchestrator for status board."""
        log.info(
            f"SwarmScorer ready — MiroShark: {MIROSHARK_URL} | "
            f"concurrency: {MAX_CONCURRENCY} | "
            f"threshold: {APPROVAL_THRESHOLD}"
        )


# ─────────────────────────────────────────────────────────────────
# STARTUP VERIFICATION
# python -m agents.swarm_scorer
# ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    log.info("Running MiroShark connection test...")
    client = MiroSharkClient(MIROSHARK_URL)

    if client.health_check():
        log.info(f"MiroShark reachable at {MIROSHARK_URL}")

        test_clip = {
            "clip_id":           "test_001",
            "streamer_name":     "teststreamer",
            "title":             "Streamer has insane reaction moment",
            "duration":          30,
            "twitch_views":      5000,
            "source":            "twitch",
            "transcript": (
                "Chat is going absolutely crazy right now. "
                "He just said he's quitting and then immediately "
                "started laughing. Nobody expected that. "
                "The whole stream just exploded."
            ),
            "suggested_caption": "bro said what 💀",
            "reason":            "Unexpected emotional flip — high clip potential",
        }

        scorer = SwarmScorerAgent()
        result = scorer._score_single_clip(test_clip)
        log.info(
            f"Test result: score={result.get('score')}, "
            f"approved={result.get('approved')}, "
            f"caption='{result.get('winning_caption')}'"
        )
    else:
        log.error(
            f"MiroShark not reachable at {MIROSHARK_URL}\n"
            "  Make sure MiroShark is running:\n"
            "  cd MiroShark && npm run dev"
        )
