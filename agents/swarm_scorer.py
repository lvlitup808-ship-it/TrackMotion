# agents/swarm_scorer.py

# ─────────────────────────────────────────────────────────────────
# Swarm Scorer — MiroShark Integration
# Takes candidate clips from ingestion, runs them through MiroShark
# simulation, returns approved clips with winning captions.
# ─────────────────────────────────────────────────────────────────

import os
import json
import time
import asyncio
import requests
from pathlib import Path
from dotenv import load_dotenv
from db.client import get_supabase
from utils.logger import Logger

load_dotenv()

MIROSHARK_URL = os.getenv("MIROSHARK_URL", "http://localhost:5001")
APPROVAL_THRESHOLD = int(os.getenv("SWARM_APPROVAL_THRESHOLD", 4))
ARCHETYPES_PATH = Path("./config/archetypes.json")
OUTPUTS_PATH = Path("./workspace/agent_outputs")

log = Logger("SWARM_SCORER")
supabase = get_supabase()

# ─────────────────────────────────────────────────────────────────
# MIROSHARK CLIENT
# Wraps the MiroShark REST API at :5001
# Verify actual endpoint paths by checking your live MiroShark
# network tab before first run.
# ─────────────────────────────────────────────────────────────────

class MiroSharkClient:

    def __init__(self, base_url: str):
        self.base = base_url
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json"})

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
            "title": f"clip_{clip['clip_id']}_{clip['streamer_name']}",
            "metadata": {
                "source": clip.get("source", "twitch"),
                "streamer": clip["streamer_name"],
                "clip_duration": clip.get("duration"),
                "twitch_views": clip.get("twitch_views", 0),
            }
        }

        log.info(f"Uploading document for clip {clip['clip_id']}")

        # Try standard upload endpoint — verify in your MiroShark network tab
        for endpoint in ["/api/documents/upload", "/api/upload", "/api/document"]:
            try:
                r = self.session.post(f"{self.base}{endpoint}", json=payload, timeout=30)
                if r.status_code in [200, 201]:
                    data = r.json()
                    doc_id = data.get("id") or data.get("document_id") or data.get("data", {}).get("id")
                    log.info(f"Document uploaded: {doc_id}")
                    return doc_id
            except Exception:
                continue

        raise RuntimeError(f"Failed to upload document to MiroShark for clip {clip['clip_id']}")

    def create_simulation(self, doc_id: str, clip: dict) -> str:
        """
        Create a simulation run with streaming fan personas.
        Returns simulation_id.
        """
        payload = {
            "document_id": doc_id,
            "agent_count": 50,          # 50 fan agents per clip
            "simulation_config": {
                "persona_context": (
                    "TikTok and Twitch streaming audience. "
                    "These are people who follow streamers on social media, "
                    "watch clips on TikTok, and engage with gaming/streaming content. "
                    "They range from hardcore fans to casual viewers who only "
                    "know a streamer from viral clips."
                ),
                "platform": "social_media",
                "topic_type": "viral_clip_analysis",
                "streamer_name": clip["streamer_name"],
            }
        }

        log.info(f"Creating simulation for doc {doc_id}")

        for endpoint in ["/api/simulations/create", "/api/simulation/create", "/api/simulate"]:
            try:
                r = self.session.post(f"{self.base}{endpoint}", json=payload, timeout=30)
                if r.status_code in [200, 201]:
                    data = r.json()
                    sim_id = data.get("id") or data.get("simulation_id") or data.get("data", {}).get("id")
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
        MiroShark simulation of 50 agents typically takes 2-5 min.
        """
        start = time.time()
        poll_interval = 10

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
                        data = r.json()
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
                        break  # Status found, wait and re-poll
                except Exception:
                    continue

            time.sleep(poll_interval)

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
        The richer this is, the better the simulation personas will react.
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
        MiroShark report structure varies — we handle multiple formats.
        """
        try:
            # Extract core sentiment data
            sentiment = self._extract_sentiment(report)
            engagement = self._extract_engagement_signals(report)
            reactions = self._extract_reactions(report)
            caption = self._extract_best_caption(report, clip)

            # Score calculation
            score = self._calculate_score(sentiment, engagement)
            approved = score >= 60  # 60+ out of 100 to post

            result = {
                "approved": approved,
                "score": score,
                "winning_caption": caption,
                "sentiment": sentiment,
                "engagement_signals": engagement,
                "top_reactions": reactions[:5],  # Top 5 agent reactions
                "raw_report_id": report.get("id") or report.get("simulation_id"),
            }

            log.info(
                f"Clip {clip['clip_id']} scored {score}/100 — "
                f"{'APPROVED' if approved else 'REJECTED'}"
            )
            return result

        except Exception as e:
            log.error(f"Report parsing failed for {clip['clip_id']}: {e}")
            # Fallback: conservative reject on parse failure
            return {
                "approved": False,
                "score": 0,
                "winning_caption": clip.get("suggested_caption", ""),
                "error": str(e),
            }

    def _extract_sentiment(self, report: dict) -> dict:
        """Pull sentiment scores from report — handles nested structures."""
        # Try multiple possible report structures
        candidates = [
            report.get("sentiment"),
            report.get("analysis", {}).get("sentiment"),
            report.get("report", {}).get("sentiment"),
            report.get("data", {}).get("sentiment"),
        ]
        for s in candidates:
            if s and isinstance(s, dict):
                return s

        # If flat structure, build from available fields
        return {
            "positive": report.get("positive_ratio", 0),
            "negative": report.get("negative_ratio", 0),
            "neutral": report.get("neutral_ratio", 0),
            "overall": report.get("overall_sentiment", "neutral"),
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
            "viral_potential": base.get("viral_potential", 0),
            "share_intent": base.get("share_intent", 0),
            "discussion_volume": base.get("discussion_volume", 0),
            "opinion_shift": base.get("opinion_shift", 0),
        }

    def _extract_reactions(self, report: dict) -> list:
        """Pull individual agent reactions/posts from simulation."""
        for key in ["posts", "agent_posts", "reactions", "simulation_posts",
                    "data.posts", "report.posts"]:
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
        Find the most-engaged post from the simulation to use as caption.
        Falls back to clip's original suggested caption.
        """
        reactions = self._extract_reactions(report)

        if reactions:
            # Pick shortest reaction under 120 chars — TikTok caption style
            short_reactions = [r for r in reactions if 10 < len(r) < 120]
            if short_reactions:
                return short_reactions[0]

        # Check for explicit caption suggestions in report
        for key in ["suggested_caption", "top_caption", "best_post",
                    "analysis.recommended_caption"]:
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
        Weighted score combining sentiment and engagement signals.
        0-100 scale. 60+ = approved for posting.
        """
        pos = float(sentiment.get("positive", 0))
        neg = float(sentiment.get("negative", 0))
        viral = float(engagement.get("viral_potential", 0))
        share = float(engagement.get("share_intent", 0))
        discuss = float(engagement.get("discussion_volume", 0))

        # Normalize if values are 0-1 scale
        if pos <= 1.0:
            pos *= 100
            neg *= 100
            viral *= 100
            share *= 100
            discuss *= 100

        # Weighted formula
        score = (
            (pos * 0.30) +           # Positive reaction weight
            (viral * 0.35) +          # Viral potential — highest weight
            (share * 0.20) +          # Share intent
            (discuss * 0.10) +        # Discussion volume (controversy is ok)
            max(0, (50 - neg) * 0.05) # Penalty for high negativity
        )

        return min(100, max(0, int(score)))


# ─────────────────────────────────────────────────────────────────
# SWARM SCORER — MAIN CLASS
# Orchestrates the full MiroShark flow per candidate clip
# ─────────────────────────────────────────────────────────────────

class SwarmScorerAgent:

    def __init__(self):
        self.miroshark = MiroSharkClient(MIROSHARK_URL)
        self.parser = ReportParser()

    def run(self, candidates: dict) -> dict:
        """
        Main entry point. Called by orchestrator.
        Input:  candidates.json from ingestion agent
        Output: swarm_scores.json with approved/rejected + captions
        """
        clips = candidates.get("clips", [])
        log.info(f"Starting swarm scoring for {len(clips)} candidates")

        # Confirm MiroShark is live
        if not self.miroshark.health_check():
            log.error(
                "MiroShark not reachable at "
                f"{MIROSHARK_URL}. Is it running? (npm run dev in MiroShark dir)"
            )
            return self._empty_result(clips)

        results = []
        for clip in clips:
            result = self._score_single_clip(clip)
            results.append(result)
            # Brief pause between clips — don't hammer MiroShark
            time.sleep(2)

        approved_count = sum(1 for r in results if r.get("approved"))
        log.info(f"Swarm scoring complete: {approved_count}/{len(results)} approved")

        output = {
            "clips": results,
            "total": len(results),
            "approved": approved_count,
            "rejected": len(results) - approved_count,
            "scored_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

        # Write to DB
        self._save_scores_to_db(results)

        return output

    def _score_single_clip(self, clip: dict) -> dict:
        """
        Full MiroShark pipeline for one clip:
        upload → simulate → report → parse → score
        """
        clip_id = clip.get("clip_id", "unknown")
        log.info(f"Scoring clip: {clip_id} ({clip.get('streamer_name')})")

        base_result = {**clip, "approved": False, "score": 0,
                       "winning_caption": clip.get("suggested_caption", "")}

        try:
            # Step 1 — Upload document to MiroShark
            doc_id = self.miroshark.upload_document(clip)

            # Step 2 — Create simulation
            sim_id = self.miroshark.create_simulation(doc_id, clip)

            # Step 3 — Start simulation
            started = self.miroshark.start_simulation(sim_id)
            if not started:
                log.error(f"Could not start simulation for {clip_id}")
                return base_result

            # Step 4 — Poll until complete (5 min timeout)
            completed = self.miroshark.poll_until_complete(sim_id, timeout_seconds=300)
            if not completed:
                return base_result

            # Step 5 — Fetch report
            report = self.miroshark.get_report(sim_id)

            # Step 6 — Parse report into vote + caption
            scoring = self.parser.parse(report, clip)

            return {
                **clip,
                **scoring,
                "miroshark_sim_id": sim_id,
                "miroshark_doc_id": doc_id,
            }

        except Exception as e:
            log.error(f"Swarm scoring failed for {clip_id}: {e}")
            return base_result

    def _save_scores_to_db(self, results: list):
        """Persist swarm scores to Supabase."""
        for result in results:
            try:
                supabase.table("clip_candidates").update({
                    "status": "approved" if result.get("approved") else "rejected",
                    "swarm_score": result.get("score", 0),
                    "winning_caption": result.get("winning_caption", ""),
                    "miroshark_sim_id": result.get("miroshark_sim_id"),
                }).eq("clip_id", result["clip_id"]).execute()
            except Exception as e:
                log.error(f"DB save failed for {result.get('clip_id')}: {e}")

    def _empty_result(self, clips: list) -> dict:
        """Return empty result when MiroShark is unreachable."""
        return {
            "clips": [{**c, "approved": False, "score": 0} for c in clips],
            "total": len(clips),
            "approved": 0,
            "rejected": len(clips),
            "error": "MiroShark unreachable",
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
        log.info(f"SwarmScorer ready — MiroShark: {MIROSHARK_URL}")


# ─────────────────────────────────────────────────────────────────
# STARTUP VERIFICATION
# Run this directly to confirm MiroShark is wired correctly
# python -m agents.swarm_scorer
# ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    log.info("Running MiroShark connection test...")
    client = MiroSharkClient(MIROSHARK_URL)

    if client.health_check():
        log.info(f"✓ MiroShark reachable at {MIROSHARK_URL}")

        # Test with a dummy clip
        test_clip = {
            "clip_id": "test_001",
            "streamer_name": "teststreamer",
            "title": "Streamer has insane reaction moment",
            "duration": 30,
            "twitch_views": 5000,
            "source": "twitch",
            "transcript": (
                "Chat is going absolutely crazy right now. "
                "He just said he's quitting and then immediately "
                "started laughing. Nobody expected that. "
                "The whole stream just exploded."
            ),
            "suggested_caption": "bro said what 💀",
            "reason": "Unexpected emotional flip — high clip potential",
        }

        scorer = SwarmScorerAgent()
        result = scorer._score_single_clip(test_clip)
        log.info(f"Test result: score={result.get('score')}, "
                 f"approved={result.get('approved')}, "
                 f"caption='{result.get('winning_caption')}'")
    else:
        log.error(
            f"✗ MiroShark not reachable at {MIROSHARK_URL}\n"
            "  Make sure MiroShark is running:\n"
            "  cd MiroShark && npm run dev"
        )
