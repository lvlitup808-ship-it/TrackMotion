# db/client.py — stub for local testing without Supabase

class _FakeTable:
    def update(self, data):
        return self
    def eq(self, col, val):
        return self
    def execute(self):
        return {"data": [], "error": None}

class _FakeSupabase:
    def table(self, name):
        return _FakeTable()

_client = _FakeSupabase()

def get_supabase():
    return _client
