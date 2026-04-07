# agents/orchestrator.py

# ─────────────────────────────────────────────────────────────────
# Orchestrator — Full Pipeline Runner
# Ingest → Score → Save → (future: Post)
# This is the single entry point for running the entire agent stack.
# ─────────────────────────────────────────────────────────────────

import os
import json
import time
from pathlib import Path
from dotenv import load_dotenv
from agents.ingestion import IngestionAgent
from agents.swarm_scorer import SwarmScorerAgent
from db.client import get_supabase
from utils.logger import Logger

load_dotenv()

OUTPUTS_PATH     = Path(os.getenv("OUTPUTS_PATH", "./workspace/agent_outputs"))
TARGET_STREAMERS = [
    s.strip()
    for s in os.getenv("TARGET_STREAMERS", "xQc,Pokimane,Mizkif,KaiCenat").split(",")
    if s.strip()
]

log      = Logger("ORCHESTRATOR")
supabase = get_supabase()


class Orchestrator:
    """
    Runs the full SwarmScorer pipeline end to end.

    Flow:
        1. IngestionAgent   — fetch clips from Twitch
        2. SwarmScorerAgent — score clips through MiroShark simulation
        3. Save run record  — write audit log to scoring_runs table
        4. Write output     — JSON dump to workspace/agent_outputs/

    Usage:
        orch   = Orchestrator()
        result = orch.run()                        # uses TARGET_STREAMERS from .env
        result = orch.run(streamers=["xQc"])       # specific streamers
        result = orch.run(candidates={"clips": [...]})  # skip ingestion
    """

    def __init__(self):
        self.ingestion = IngestionAgent()
        self.scorer    = SwarmScorerAgent()

    def run(
        self,
        streamers: list[str] | None = None,
        candidates: dict | None = None,
        days_back: int = 7,
    ) -> dict:
        """
        Main entry point.

        Args:
            streamers:   Twitch login names to ingest. Defaults to TARGET_STREAMERS.
            candidates:  Pre-built candidates dict. If provided, skips ingestion.
            days_back:   How many days back to pull clips from Twitch.

        Returns:
            Full result dict with clips, scores, and run metadata.
        """
        run_id   = f"run_{int(time.time())}"
        t_start  = time.time()

        log.info(f"Pipeline starting — run_id: {run_id}")
        run_record_id = self._create_run_record()

        try:
            # ── Step 1: Ingestion ───────────────────────────────────
            if candidates is None:
                log.info("Step 1/2 — Ingesting clips from Twitch")
                candidates = self.ingestion.run(
                    streamers=streamers or TARGET_STREAMERS,
                    days_back=days_back,
                )
            else:
                log.info(
                    f"Step 1/2 — Skipping ingestion "
                    f"({len(candidates.get('clips', []))} candidates provided)"
                )

            clip_count = len(candidates.get("clips", []))
            if clip_count == 0:
                log.warn("No candidates to score — pipeline done early")
                return self._empty_result(run_id, "No candidates found")

            # ── Step 2: Scoring ─────────────────────────────────────
            log.info(f"Step 2/2 — Scoring {clip_count} candidates through MiroShark")
            scores = self.scorer.run(candidates)

            # ── Finalize ────────────────────────────────────────────
            elapsed = round(time.time() - t_start, 1)
            result  = {
                **scores,
                "run_id":      run_id,
                "elapsed_s":   elapsed,
                "pipeline_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }

            log.info(
                f"Pipeline complete — run_id: {run_id} | "
                f"{scores.get('approved', 0)}/{scores.get('total', 0)} approved | "
                f"{elapsed}s"
            )

            self._finish_run_record(run_record_id, result)
            self._write_output(run_id, result)

            return result

        except Exception as e:
            elapsed = round(time.time() - t_start, 1)
            log.error(f"Pipeline failed after {elapsed}s: {e}")
            self._fail_run_record(run_record_id, str(e))
            return self._empty_result(run_id, str(e))

    # ─────────────────────────────────────────────────────────────
    # Run record helpers (scoring_runs table)
    # ─────────────────────────────────────────────────────────────

    def _create_run_record(self) -> str | None:
        """Insert a new scoring_runs row and return its ID."""
        try:
            result = (
                supabase
                .table("scoring_runs")
                .insert({"triggered_by": "manual"})
                .execute()
            )
            rows = result.data or []
            return rows[0].get("id") if rows else None
        except Exception as e:
            log.warn(f"Could not create run record: {e}")
            return None

    def _finish_run_record(self, record_id: str | None, result: dict):
        """Update scoring_runs row with final stats."""
        if not record_id:
            return
        try:
            supabase.table("scoring_runs").update({
                "finished_at":   time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "total_clips":   result.get("total", 0),
                "approved_clips": result.get("approved", 0),
                "rejected_clips": result.get("rejected", 0),
                "elapsed_s":     result.get("elapsed_s"),
            }).eq("id", record_id).execute()
        except Exception as e:
            log.warn(f"Could not update run record: {e}")

    def _fail_run_record(self, record_id: str | None, error: str):
        """Mark a run record as failed."""
        if not record_id:
            return
        try:
            supabase.table("scoring_runs").update({
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "error":       error,
            }).eq("id", record_id).execute()
        except Exception as e:
            log.warn(f"Could not fail run record: {e}")

    # ─────────────────────────────────────────────────────────────
    # Output helpers
    # ─────────────────────────────────────────────────────────────

    def _write_output(self, run_id: str, result: dict):
        """Write the full result to workspace/agent_outputs/{run_id}.json."""
        try:
            OUTPUTS_PATH.mkdir(parents=True, exist_ok=True)
            out_file = OUTPUTS_PATH / f"{run_id}.json"
            with open(out_file, "w") as f:
                json.dump(result, f, indent=2, default=str)
            log.info(f"Output written: {out_file}")
        except Exception as e:
            log.warn(f"Could not write output file: {e}")

    def _empty_result(self, run_id: str, reason: str) -> dict:
        return {
            "clips":       [],
            "total":       0,
            "approved":    0,
            "rejected":    0,
            "run_id":      run_id,
            "error":       reason,
            "pipeline_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }


# ─────────────────────────────────────────────────────────────────
# CLI entry point
# python -m agents.orchestrator
# python -m agents.orchestrator --streamers xQc Pokimane
# ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    streamers = None
    if "--streamers" in sys.argv:
        idx       = sys.argv.index("--streamers")
        streamers = sys.argv[idx + 1:]

    orch   = Orchestrator()
    result = orch.run(streamers=streamers)

    print("\n" + "═" * 60)
    print("  PIPELINE RESULTS")
    print("═" * 60)

    for clip in result.get("clips", []):
        status  = "✅ APPROVED" if clip.get("approved") else "❌ REJECTED"
        caption = clip.get("winning_caption", "")
        print(f"\n  {status}  [{clip.get('clip_id')}]")
        print(f"  Streamer: {clip.get('streamer_name')}")
        print(f"  Score:    {clip.get('score', 0)}/100")
        if caption:
            print(f"  Caption:  {caption}")

    print(f"\n  Total:    {result.get('approved', 0)}/{result.get('total', 0)} approved")
    print(f"  Elapsed:  {result.get('elapsed_s', 0)}s")
    print(f"  Run ID:   {result.get('run_id')}\n")
