# agents/ingestion.py

# ─────────────────────────────────────────────────────────────────
# Ingestion Agent — Twitch Clip Fetcher
# Pulls top clips from target streamers via Twitch Helix API,
# filters by views/duration, deduplicates against existing DB records,
# and returns a candidates dict ready for SwarmScorerAgent.
# ─────────────────────────────────────────────────────────────────

import os
import time
import requests
from datetime import datetime, timezone, timedelta
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv
from db.client import get_supabase
from utils.logger import Logger

load_dotenv()

TWITCH_CLIENT_ID     = os.getenv("TWITCH_CLIENT_ID", "")
TWITCH_CLIENT_SECRET = os.getenv("TWITCH_CLIENT_SECRET", "")
TARGET_STREAMERS     = [
    s.strip()
    for s in os.getenv("TARGET_STREAMERS", "xQc,Pokimane,Mizkif,KaiCenat").split(",")
    if s.strip()
]
CLIPS_PER_STREAMER   = int(os.getenv("CLIPS_PER_STREAMER", 10))
MIN_CLIP_VIEWS       = int(os.getenv("MIN_CLIP_VIEWS", 1000))
MAX_CLIP_DURATION    = int(os.getenv("MAX_CLIP_DURATION", 90))

TWITCH_AUTH_URL = "https://id.twitch.tv/oauth2/token"
TWITCH_API_URL  = "https://api.twitch.tv/helix"

log      = Logger("INGESTION")
supabase = get_supabase()


def _make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=5, pool_maxsize=10)
    session.mount("https://", adapter)
    return session


class TwitchClient:
    """Wraps the Twitch Helix API with OAuth app-token management."""

    def __init__(self):
        self.session      = _make_session()
        self._token       = None
        self._token_expiry = 0

    def _get_token(self) -> str:
        """Fetch or refresh an app access token using client credentials."""
        if self._token and time.time() < self._token_expiry - 60:
            return self._token

        if not TWITCH_CLIENT_ID or not TWITCH_CLIENT_SECRET:
            raise RuntimeError(
                "TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET must be set in .env. "
                "Create an app at https://dev.twitch.tv/console/apps"
            )

        r = self.session.post(TWITCH_AUTH_URL, params={
            "client_id":     TWITCH_CLIENT_ID,
            "client_secret": TWITCH_CLIENT_SECRET,
            "grant_type":    "client_credentials",
        }, timeout=10)
        r.raise_for_status()

        data               = r.json()
        self._token        = data["access_token"]
        self._token_expiry = time.time() + data.get("expires_in", 3600)
        log.debug("Twitch token refreshed")
        return self._token

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._get_token()}",
            "Client-Id":     TWITCH_CLIENT_ID,
        }

    def get_broadcaster_id(self, login: str) -> str | None:
        """Resolve streamer login name → Twitch user ID."""
        r = self.session.get(
            f"{TWITCH_API_URL}/users",
            headers=self._headers(),
            params={"login": login},
            timeout=10,
        )
        if r.status_code != 200:
            log.warn(f"Failed to resolve user '{login}': HTTP {r.status_code}")
            return None
        data = r.json().get("data", [])
        if not data:
            log.warn(f"Streamer '{login}' not found on Twitch")
            return None
        return data[0]["id"]

    def get_clips(
        self,
        broadcaster_id: str,
        limit: int = 20,
        started_at: str | None = None,
    ) -> list[dict]:
        """
        Fetch top clips for a broadcaster.
        started_at — ISO 8601 string, e.g. clips from the last 7 days.
        Returns raw Twitch clip objects.
        """
        params = {
            "broadcaster_id": broadcaster_id,
            "first":          min(limit, 100),  # Twitch max per page = 100
        }
        if started_at:
            params["started_at"] = started_at

        r = self.session.get(
            f"{TWITCH_API_URL}/clips",
            headers=self._headers(),
            params=params,
            timeout=15,
        )
        if r.status_code != 200:
            log.warn(f"Clips fetch failed for broadcaster {broadcaster_id}: HTTP {r.status_code}")
            return []

        clips = r.json().get("data", [])
        log.debug(f"Fetched {len(clips)} clips for broadcaster {broadcaster_id}")
        return clips


class IngestionAgent:
    """
    Main ingestion agent.
    Fetches clips from Twitch, filters them, deduplicates against DB,
    and returns a candidates dict for SwarmScorerAgent.run().
    """

    def __init__(self):
        self.twitch = TwitchClient()

    def run(
        self,
        streamers: list[str] | None = None,
        days_back: int = 7,
    ) -> dict:
        """
        Main entry point. Called by Orchestrator or directly.

        Args:
            streamers:  List of Twitch login names. Defaults to TARGET_STREAMERS.
            days_back:  Only consider clips from the last N days.

        Returns:
            {"clips": [...]}  — ready to pass to SwarmScorerAgent.run()
        """
        streamers = streamers or TARGET_STREAMERS
        log.info(
            f"Starting ingestion — streamers: {streamers} | "
            f"days_back: {days_back} | limit/streamer: {CLIPS_PER_STREAMER}"
        )

        if not TWITCH_CLIENT_ID or not TWITCH_CLIENT_SECRET:
            log.warn(
                "No Twitch credentials set — returning mock candidates for testing. "
                "Set TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET in .env."
            )
            return self._mock_candidates()

        started_at = (
            datetime.now(timezone.utc) - timedelta(days=days_back)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        all_candidates = []
        existing_ids   = self._get_existing_clip_ids()

        for login in streamers:
            try:
                candidates = self._ingest_streamer(login, started_at, existing_ids)
                all_candidates.extend(candidates)
            except Exception as e:
                log.error(f"Failed to ingest clips for '{login}': {e}")

        log.info(f"Ingestion complete — {len(all_candidates)} new candidates found")

        # Persist new candidates to DB with 'pending' status
        self._save_candidates_to_db(all_candidates)

        return {"clips": all_candidates}

    def _ingest_streamer(
        self,
        login: str,
        started_at: str,
        existing_ids: set,
    ) -> list[dict]:
        """Fetch, filter, and format clips for one streamer."""
        broadcaster_id = self.twitch.get_broadcaster_id(login)
        if not broadcaster_id:
            return []

        raw_clips = self.twitch.get_clips(
            broadcaster_id,
            limit=CLIPS_PER_STREAMER * 3,  # over-fetch to account for filtering
            started_at=started_at,
        )

        candidates = []
        for clip in raw_clips:
            clip_id = clip.get("id")
            if not clip_id or clip_id in existing_ids:
                continue  # skip already-processed clips

            view_count = clip.get("view_count", 0)
            duration   = clip.get("duration", 0)

            if view_count < MIN_CLIP_VIEWS:
                log.debug(f"Skipping {clip_id} — views {view_count} < {MIN_CLIP_VIEWS}")
                continue
            if duration > MAX_CLIP_DURATION:
                log.debug(f"Skipping {clip_id} — duration {duration}s > {MAX_CLIP_DURATION}s")
                continue

            candidates.append(self._format_clip(clip, login))

            if len(candidates) >= CLIPS_PER_STREAMER:
                break

        log.info(
            f"Streamer '{login}': {len(candidates)} candidates "
            f"(from {len(raw_clips)} fetched, {len(existing_ids)} already known)"
        )
        return candidates

    def _format_clip(self, clip: dict, streamer_login: str) -> dict:
        """Convert raw Twitch clip object to SwarmScorer candidate format."""
        title    = clip.get("title", "Untitled Clip")
        duration = clip.get("duration", 0)

        return {
            "clip_id":          clip["id"],
            "streamer_name":    clip.get("broadcaster_name") or streamer_login,
            "title":            title,
            "source":           "twitch",
            "duration":         int(duration),
            "twitch_views":     clip.get("view_count", 0),
            "twitch_url":       clip.get("url", ""),
            "thumbnail_url":    clip.get("thumbnail_url", ""),
            "language":         clip.get("language", "en"),
            "created_at_source": clip.get("created_at", ""),

            # Transcript not available from Twitch API directly.
            # In production, pipe the clip URL through Whisper or similar.
            "transcript":       f"[Clip: {title}]",

            "context":          (
                f"Twitch clip from {clip.get('broadcaster_name', streamer_login)}. "
                f"Recorded during a live stream. "
                f"{clip.get('view_count', 0):,} views on Twitch."
            ),
            "suggested_caption": self._generate_caption_hint(title),
        }

    @staticmethod
    def _generate_caption_hint(title: str) -> str:
        """
        Generate a rough caption hint from the clip title.
        MiroShark simulation will refine this into the winning caption.
        """
        title = title.strip()
        if not title or title == "Untitled Clip":
            return ""
        # Lowercase, trim trailing punctuation for caption style
        hint = title.rstrip(".!?").strip()
        return hint if len(hint) <= 120 else hint[:117] + "..."

    def _get_existing_clip_ids(self) -> set:
        """Fetch clip IDs already in the DB to avoid re-scoring."""
        try:
            result = (
                supabase
                .table("clip_candidates")
                .select("clip_id")
                .execute()
            )
            ids = {row["clip_id"] for row in (result.data or [])}
            log.debug(f"Found {len(ids)} existing clips in DB")
            return ids
        except Exception as e:
            log.warn(f"Could not fetch existing clip IDs: {e}")
            return set()

    def _save_candidates_to_db(self, candidates: list[dict]):
        """Insert new candidates into Supabase with status='pending'."""
        if not candidates:
            return
        rows = [
            {
                "clip_id":           c["clip_id"],
                "streamer_name":     c["streamer_name"],
                "title":             c.get("title"),
                "source":            c.get("source", "twitch"),
                "duration":          c.get("duration"),
                "twitch_views":      c.get("twitch_views", 0),
                "twitch_url":        c.get("twitch_url"),
                "thumbnail_url":     c.get("thumbnail_url"),
                "language":          c.get("language", "en"),
                "created_at_source": c.get("created_at_source"),
                "transcript":        c.get("transcript"),
                "context":           c.get("context"),
                "suggested_caption": c.get("suggested_caption"),
                "status":            "pending",
            }
            for c in candidates
        ]
        try:
            supabase.table("clip_candidates").upsert(
                rows, on_conflict="clip_id"
            ).execute()
            log.info(f"Saved {len(rows)} candidates to DB")
        except Exception as e:
            log.error(f"Failed to save candidates to DB: {e}")

    def _mock_candidates(self) -> dict:
        """
        Returns realistic mock candidates when Twitch credentials are absent.
        Used for development and dashboard demos.
        """
        return {
            "clips": [
                {
                    "clip_id":          "mock_clip_001",
                    "streamer_name":    "xQc",
                    "title":            "xQc rage quits then immediately comes back",
                    "source":           "twitch",
                    "duration":         28,
                    "twitch_views":     42000,
                    "twitch_url":       "",
                    "thumbnail_url":    "",
                    "transcript":       "I'm done. I'm actually done this time. [leaves] [returns 4 seconds later] okay one more game.",
                    "context":          "Viewer clip from a 14-hour stream. xQc is known for rage quitting and returning immediately.",
                    "suggested_caption": "mans said one more game 💀",
                },
                {
                    "clip_id":          "mock_clip_002",
                    "streamer_name":    "Mizkif",
                    "title":            "Mizkif falls asleep mid-sentence on stream",
                    "source":           "twitch",
                    "duration":         35,
                    "twitch_views":     11000,
                    "twitch_url":       "",
                    "thumbnail_url":    "",
                    "transcript":       "So I was just thinking about how we could— [snoring]. Chat: OMEGALUL he's gone.",
                    "context":          "Late night stream, 3am. Mizkif was talking about stream plans.",
                    "suggested_caption": "stream ended differently than expected",
                },
                {
                    "clip_id":          "mock_clip_003",
                    "streamer_name":    "KaiCenat",
                    "title":            "Kai Cenat breaks his own hype record live",
                    "source":           "twitch",
                    "duration":         60,
                    "twitch_views":     210000,
                    "twitch_url":       "",
                    "thumbnail_url":    "",
                    "transcript":       "CHAT. CHAT LOOK AT THE NUMBERS. WE JUST BROKE IT. WE ACTUALLY BROKE IT BRO. I can't believe this. Thank you guys so much.",
                    "context":          "Record-breaking subathon moment. Chat was 150k+ concurrent viewers.",
                    "suggested_caption": "historic 🏆",
                },
            ]
        }
