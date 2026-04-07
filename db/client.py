# db/client.py
# Supabase client with graceful stub fallback when credentials are absent.
# Uses the service role key — never expose this in client-side code.

import os
from utils.logger import Logger

log = Logger("DB")

# ─────────────────────────────────────────────────────────────────
# STUB — used when SUPABASE_URL / SUPABASE_KEY are not set.
# All operations are no-ops and log a warning.
# ─────────────────────────────────────────────────────────────────

class _StubResult:
    def __init__(self):
        self.data  = []
        self.error = None


class _StubTable:
    def __init__(self, name: str):
        self._name = name

    def select(self, *args, **kwargs):
        return self

    def insert(self, data, **kwargs):
        log.warn(f"[STUB] INSERT into {self._name} ignored — no Supabase credentials")
        return self

    def upsert(self, data, **kwargs):
        log.warn(f"[STUB] UPSERT into {self._name} ignored — no Supabase credentials")
        return self

    def update(self, data):
        return self

    def eq(self, col, val):
        return self

    def order(self, col, **kwargs):
        return self

    def limit(self, n):
        return self

    def execute(self):
        return _StubResult()


class _StubSupabase:
    def table(self, name: str) -> _StubTable:
        return _StubTable(name)


# ─────────────────────────────────────────────────────────────────
# FACTORY — returns real Supabase client or stub
# ─────────────────────────────────────────────────────────────────

_client = None


def get_supabase():
    """
    Returns a Supabase client if SUPABASE_URL and SUPABASE_KEY are set,
    otherwise returns a stub that logs warnings and no-ops all operations.

    Call once at module level — the client is cached after first call.
    """
    global _client
    if _client is not None:
        return _client

    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_KEY", "").strip()

    if url and key:
        try:
            from supabase import create_client
            _client = create_client(url, key)
            log.info(f"Supabase connected: {url}")
        except Exception as e:
            log.error(f"Supabase connection failed: {e} — falling back to stub")
            _client = _StubSupabase()
    else:
        log.warn(
            "SUPABASE_URL / SUPABASE_KEY not set — running with stub DB. "
            "Set them in .env to persist scores."
        )
        _client = _StubSupabase()

    return _client
