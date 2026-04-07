"""
server.py — SwarmScorer Local Dashboard
Run:  python server.py
Open: http://localhost:3000

Routes:
  GET  /              — Dashboard UI
  GET  /stream        — SSE scoring stream (?mode=mock|real)
  GET  /api/status    — Health check for all components
  GET  /api/clips     — All scored clips from DB
  POST /api/run       — Trigger a real pipeline run (JSON body optional)
"""

import json
import time
import threading
from flask import Flask, Response, request, jsonify, render_template_string
from unittest.mock import MagicMock
from db.client import get_supabase
from agents.swarm_scorer import SwarmScorerAgent
from agents.ingestion import IngestionAgent
from agents.orchestrator import Orchestrator
import requests as _requests

app      = Flask(__name__)
supabase = get_supabase()

# ── Background run state ─────────────────────────────────────────
_run_lock   = threading.Lock()
_run_active = False


# ─────────────────────────────────────────────────────────────────
# MOCK DATA (used when mode=mock or MiroShark is offline)
# ─────────────────────────────────────────────────────────────────

MOCK_REPORTS = [
    {
        "id": "sim_mock_001",
        "sentiment": {
            "positive": 0.78, "negative": 0.10,
            "neutral": 0.12, "overall": "positive",
        },
        "engagement": {
            "viral_potential": 0.82, "share_intent": 0.71,
            "discussion_volume": 0.65, "opinion_shift": 0.40,
        },
        "posts": [
            {"content": "bro literally said that with full confidence 💀"},
            {"content": "i replayed this 6 times"},
            {"content": "the chat reaction makes it even better lmao"},
        ],
    },
    {
        "id": "sim_mock_002",
        "sentiment": {
            "positive": 0.42, "negative": 0.38,
            "neutral": 0.20, "overall": "mixed",
        },
        "engagement": {
            "viral_potential": 0.34, "share_intent": 0.27,
            "discussion_volume": 0.55, "opinion_shift": 0.65,
        },
        "posts": [
            {"content": "mid clip honestly"},
            {"content": "seen better from this streamer ngl"},
        ],
    },
    {
        "id": "sim_mock_003",
        "sentiment": {
            "positive": 0.91, "negative": 0.04,
            "neutral": 0.05, "overall": "very positive",
        },
        "engagement": {
            "viral_potential": 0.95, "share_intent": 0.88,
            "discussion_volume": 0.80, "opinion_shift": 0.15,
        },
        "posts": [
            {"content": "this is genuinely top 5 clips of the year"},
            {"content": "crying laughing rn 😭😭😭"},
            {"content": "clipped and sent to the whole group chat"},
        ],
    },
]


def _make_mock_client(report_idx: int) -> MagicMock:
    client = MagicMock()
    client.health_check.return_value        = True
    client.upload_document.return_value     = f"doc_mock_{report_idx:03d}"
    client.create_simulation.return_value   = f"sim_mock_{report_idx:03d}"
    client.start_simulation.return_value    = True
    client.poll_until_complete.return_value = True
    client.get_report.return_value          = MOCK_REPORTS[report_idx % len(MOCK_REPORTS)]
    return client


# ─────────────────────────────────────────────────────────────────
# SSE HELPERS
# ─────────────────────────────────────────────────────────────────

def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, default=str)}\n\n"


def _score_clips_mock(clips: list):
    """Generator: score clips with mocked MiroShark, yields SSE events."""
    scorer = SwarmScorerAgent()
    yield _sse({"type": "start", "total": len(clips), "mode": "mock"})

    results = []
    for i, clip in enumerate(clips):
        yield _sse({
            "type":     "scoring",
            "clip_id":  clip["clip_id"],
            "streamer": clip["streamer_name"],
            "title":    clip.get("title", ""),
        })
        time.sleep(1.2)  # simulate network latency

        scorer.miroshark = _make_mock_client(i)
        result = scorer._score_single_clip(clip)
        results.append(result)
        yield _sse({"type": "result", **result})
        time.sleep(0.4)

    approved = sum(1 for r in results if r.get("approved"))
    yield _sse({"type": "done", "approved": approved, "total": len(results)})


def _score_clips_real(clips: list):
    """Generator: score clips against real MiroShark, yields SSE events."""
    scorer = SwarmScorerAgent()

    if not scorer.miroshark.health_check():
        yield _sse({"type": "error", "message": f"MiroShark not reachable. Is it running?"})
        return

    yield _sse({"type": "start", "total": len(clips), "mode": "real"})

    for clip in clips:
        yield _sse({
            "type":     "scoring",
            "clip_id":  clip["clip_id"],
            "streamer": clip["streamer_name"],
            "title":    clip.get("title", ""),
        })
        result = scorer._score_single_clip(clip)
        yield _sse({"type": "result", **result})

    approved = 0  # counted server-side
    yield _sse({"type": "done", "approved": approved, "total": len(clips)})


# ─────────────────────────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────────────────────────

@app.route("/stream")
def stream():
    """
    SSE stream for real-time clip scoring.
    Query params:
      ?mode=mock  (default) — uses mock MiroShark
      ?mode=real             — uses live MiroShark at MIROSHARK_URL
    """
    mode = request.args.get("mode", "mock")

    ingestion = IngestionAgent()
    candidates = ingestion._mock_candidates()["clips"]

    def generate():
        if mode == "real":
            yield from _score_clips_real(candidates)
        else:
            yield from _score_clips_mock(candidates)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/status")
def api_status():
    """Health check for all pipeline components."""
    from agents.swarm_scorer import MIROSHARK_URL
    import os

    miroshark_ok = False
    try:
        r = _requests.get(f"{MIROSHARK_URL}/api/health", timeout=3)
        miroshark_ok = r.status_code == 200
    except Exception:
        pass

    supabase_ok = False
    try:
        result = supabase.table("clip_candidates").select("clip_id").limit(1).execute()
        supabase_ok = result.error is None
    except Exception:
        pass

    twitch_ok = bool(
        os.getenv("TWITCH_CLIENT_ID") and os.getenv("TWITCH_CLIENT_SECRET")
    )

    return jsonify({
        "miroshark": {"ok": miroshark_ok, "url": MIROSHARK_URL},
        "supabase":  {"ok": supabase_ok},
        "twitch":    {"ok": twitch_ok, "note": "credentials present" if twitch_ok else "no credentials set"},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })


@app.route("/api/clips")
def api_clips():
    """Return all scored clips from Supabase, newest first."""
    try:
        result = (
            supabase
            .table("clip_candidates")
            .select("*")
            .order("scored_at", desc=True)
            .limit(100)
            .execute()
        )
        return jsonify({"clips": result.data or [], "total": len(result.data or [])})
    except Exception as e:
        return jsonify({"error": str(e), "clips": []}), 500


@app.route("/api/run", methods=["POST"])
def api_run():
    """
    Trigger a full pipeline run.
    Optional JSON body: {"streamers": ["xQc", "Pokimane"], "days_back": 7}
    Returns immediately with run_id; pipeline runs in background.
    """
    global _run_active

    with _run_lock:
        if _run_active:
            return jsonify({"error": "A run is already in progress"}), 409
        _run_active = True

    body       = request.get_json(silent=True) or {}
    streamers  = body.get("streamers")
    days_back  = int(body.get("days_back", 7))
    run_id     = f"run_{int(time.time())}"

    def _run():
        global _run_active
        try:
            orch = Orchestrator()
            orch.run(streamers=streamers, days_back=days_back)
        finally:
            with _run_lock:
                _run_active = False

    t = threading.Thread(target=_run, daemon=True)
    t.start()

    return jsonify({
        "run_id":  run_id,
        "status":  "started",
        "message": "Pipeline running in background. Check /api/clips for results.",
    })


@app.route("/")
def index():
    return render_template_string(DASHBOARD_HTML)


# ─────────────────────────────────────────────────────────────────
# DASHBOARD HTML
# ─────────────────────────────────────────────────────────────────

DASHBOARD_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>SwarmScorer — MiroShark Dashboard</title>
  <style>
    *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: #0d0d0f; color: #e8e8e8;
      font-family: 'SF Mono', 'Fira Code', monospace;
      min-height: 100vh; padding: 28px 20px;
    }

    /* ── Header ── */
    header { display: flex; align-items: center; gap: 14px; margin-bottom: 28px; }
    header .shark { font-size: 2rem; }
    header h1 { font-size: 1.25rem; font-weight: 700; color: #fff; }
    header p  { font-size: 0.72rem; color: #555; margin-top: 3px; }

    /* ── Status bar ── */
    #status-bar {
      display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 22px;
    }
    .status-chip {
      font-size: 0.68rem; padding: 4px 10px; border-radius: 20px;
      border: 1px solid #2a2a2e; background: #17171a; color: #666;
    }
    .status-chip.ok    { border-color: #4ade8044; color: #4ade80; }
    .status-chip.error { border-color: #f8717144; color: #f87171; }
    .status-chip.warn  { border-color: #f59e0b44; color: #f59e0b; }

    /* ── Stats ── */
    .stats { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 22px; }
    .stat {
      background: #17171a; border: 1px solid #2a2a2e;
      border-radius: 10px; padding: 14px 20px; min-width: 110px;
    }
    .stat .label { font-size: 0.62rem; color: #555; text-transform: uppercase; letter-spacing: .08em; }
    .stat .value { font-size: 1.6rem; font-weight: 700; color: #fff; margin-top: 4px; }
    .stat.green .value { color: #4ade80; }
    .stat.red   .value { color: #f87171; }

    /* ── Controls ── */
    .controls { display: flex; gap: 10px; margin-bottom: 22px; flex-wrap: wrap; }
    button {
      background: #7c3aed; color: #fff; border: none; border-radius: 8px;
      padding: 9px 20px; font-size: 0.82rem; font-family: inherit;
      cursor: pointer; letter-spacing: .03em; transition: background .15s;
    }
    button:hover   { background: #6d28d9; }
    button:disabled { background: #2a2a2e; color: #555; cursor: not-allowed; }
    button.secondary { background: #1e1e24; border: 1px solid #2a2a2e; }
    button.secondary:hover { background: #27272d; }
    .mode-toggle {
      display: flex; align-items: center; gap: 8px;
      font-size: 0.78rem; color: #666;
    }
    select {
      background: #17171a; color: #e8e8e8; border: 1px solid #2a2a2e;
      border-radius: 6px; padding: 7px 10px; font-family: inherit;
      font-size: 0.78rem;
    }

    /* ── Tabs ── */
    .tabs { display: flex; gap: 4px; margin-bottom: 18px; }
    .tab {
      padding: 7px 16px; border-radius: 8px; font-size: 0.78rem;
      cursor: pointer; color: #555; border: 1px solid transparent;
      transition: all .15s;
    }
    .tab.active { background: #17171a; border-color: #2a2a2e; color: #fff; }
    .tab:hover:not(.active) { color: #999; }

    /* ── Clip cards ── */
    .panel { display: none; }
    .panel.active { display: block; }

    .clips { display: flex; flex-direction: column; gap: 12px; }
    .clip-card {
      background: #17171a; border: 1px solid #2a2a2e;
      border-radius: 12px; padding: 16px 20px;
      display: grid; grid-template-columns: 1fr auto; gap: 8px;
      align-items: center; animation: fadeIn .3s ease;
    }
    @keyframes fadeIn { from { opacity:0; transform:translateY(6px); } to { opacity:1; } }
    .clip-card.scoring { border-color: #7c3aed44; background: #1a1525; }
    .clip-card.approved { border-color: #4ade8033; }
    .clip-card.rejected { border-color: #f8717133; }

    .clip-title { font-size: 0.86rem; color: #fff; font-weight: 600; }
    .clip-meta  { font-size: 0.70rem; color: #555; margin-top: 3px; }
    .clip-caption { font-size: 0.76rem; color: #a78bfa; margin-top: 8px; font-style: italic; }
    .clip-caption::before { content: '💬 '; }

    .badge {
      font-size: 0.70rem; font-weight: 700; padding: 4px 12px;
      border-radius: 20px; text-align: center; min-width: 86px;
    }
    .badge.approved { background: #14532d; color: #4ade80; }
    .badge.rejected { background: #450a0a; color: #f87171; }
    .badge.scoring  { background: #2e1065; color: #a78bfa; }

    .score-wrap { margin-top: 8px; }
    .score-bg { height: 3px; background: #2a2a2e; border-radius: 4px; overflow: hidden; }
    .score-fill { height: 100%; border-radius: 4px; transition: width .6s ease; }
    .score-label { font-size: 0.62rem; color: #444; margin-top: 3px; }

    .pulse { animation: pulse 1.2s ease-in-out infinite; }
    @keyframes pulse { 0%,100% { opacity:1; } 50% { opacity:.35; } }

    /* ── Log ── */
    #log {
      margin-top: 24px; background: #0a0a0c; border: 1px solid #1a1a1e;
      border-radius: 10px; padding: 14px; font-size: 0.70rem; color: #444;
      max-height: 160px; overflow-y: auto;
    }
    #log .entry { padding: 1px 0; }
    #log .entry.info  { color: #6b6b7a; }
    #log .entry.ok    { color: #4ade80; }
    #log .entry.warn  { color: #f59e0b; }
    #log .entry.error { color: #f87171; }

    /* ── History tab ── */
    #history-clips { display: flex; flex-direction: column; gap: 10px; }
    #history-empty { color: #444; font-size: .8rem; padding: 20px 0; }
  </style>
</head>
<body>

<header>
  <div class="shark">🦈</div>
  <div>
    <h1>SwarmScorer — MiroShark Dashboard</h1>
    <p>50 fan agents · sentiment + virality scoring · TikTok caption selection</p>
  </div>
</header>

<div id="status-bar">
  <div class="status-chip" id="chip-miroshark">MiroShark ···</div>
  <div class="status-chip" id="chip-supabase">Supabase ···</div>
  <div class="status-chip" id="chip-twitch">Twitch API ···</div>
</div>

<div class="stats">
  <div class="stat">      <div class="label">Total</div>    <div class="value" id="s-total">—</div></div>
  <div class="stat green"><div class="label">Approved</div> <div class="value" id="s-approved">—</div></div>
  <div class="stat red">  <div class="label">Rejected</div> <div class="value" id="s-rejected">—</div></div>
  <div class="stat">      <div class="label">Threshold</div><div class="value" id="s-threshold">60</div></div>
</div>

<div class="tabs">
  <div class="tab active" onclick="switchTab('live')">Live Scoring</div>
  <div class="tab" onclick="switchTab('history')">History</div>
</div>

<!-- Live tab -->
<div class="panel active" id="panel-live">
  <div class="controls">
    <button id="run-btn" onclick="runScorer()">▶ Run Scorer</button>
    <div class="mode-toggle">
      Mode:
      <select id="mode-select">
        <option value="mock">Mock (no MiroShark needed)</option>
        <option value="real">Real (MiroShark required)</option>
      </select>
    </div>
  </div>
  <div class="clips" id="clips"></div>
</div>

<!-- History tab -->
<div class="panel" id="panel-history">
  <button class="secondary" onclick="loadHistory()" style="margin-bottom:14px">↻ Refresh</button>
  <div id="history-clips"><div id="history-empty">Loading scored clips...</div></div>
</div>

<div id="log"></div>

<script>
  let approved = 0, rejected = 0, total = 0;

  // ── Status bar ─────────────────────────────────────────────────
  function loadStatus() {
    fetch('/api/status').then(r => r.json()).then(d => {
      setChip('chip-miroshark', d.miroshark.ok, 'MiroShark');
      setChip('chip-supabase',  d.supabase.ok,  'Supabase');
      setChip('chip-twitch',    d.twitch.ok,    'Twitch API');
    }).catch(() => {});
  }

  function setChip(id, ok, label) {
    const el = document.getElementById(id);
    el.textContent  = label + (ok ? ' ✓' : ' ✗');
    el.className    = 'status-chip ' + (ok ? 'ok' : 'error');
  }

  // ── Tabs ────────────────────────────────────────────────────────
  function switchTab(name) {
    document.querySelectorAll('.tab').forEach((t, i) => {
      t.classList.toggle('active', ['live','history'][i] === name);
    });
    document.querySelectorAll('.panel').forEach((p, i) => {
      p.classList.toggle('active', ['panel-live','panel-history'][i] === 'panel-' + name);
    });
    if (name === 'history') loadHistory();
  }

  // ── Stats ────────────────────────────────────────────────────────
  function updateStats() {
    document.getElementById('s-total').textContent    = total;
    document.getElementById('s-approved').textContent = approved;
    document.getElementById('s-rejected').textContent = rejected;
  }

  // ── Log ─────────────────────────────────────────────────────────
  function logEntry(msg, type = 'info') {
    const log = document.getElementById('log');
    const d   = document.createElement('div');
    d.className = 'entry ' + type;
    const ts  = new Date().toLocaleTimeString('en-US', { hour12: false });
    d.textContent = '[' + ts + '] ' + msg;
    log.prepend(d);
  }

  // ── Live scoring ─────────────────────────────────────────────────
  function runScorer() {
    const btn  = document.getElementById('run-btn');
    const mode = document.getElementById('mode-select').value;
    btn.disabled   = true;
    btn.textContent = '⏳ Scoring...';
    document.getElementById('clips').innerHTML = '';
    document.getElementById('log').innerHTML   = '';
    approved = rejected = total = 0;
    updateStats();

    const es = new EventSource('/stream?mode=' + mode);

    es.onmessage = (e) => {
      const d = JSON.parse(e.data);

      if (d.type === 'start') {
        total = d.total;
        updateStats();
        logEntry('Scoring ' + d.total + ' clips in ' + d.mode + ' mode');
      }

      else if (d.type === 'scoring') {
        logEntry('Scoring ' + d.clip_id + ' — ' + d.streamer + '...');
        const card = document.createElement('div');
        card.className = 'clip-card scoring';
        card.id = 'card-' + d.clip_id;
        card.innerHTML = '<div><div class="clip-title">' + d.title + '</div>' +
          '<div class="clip-meta">' + d.streamer + ' · running simulation...</div></div>' +
          '<div class="badge scoring pulse">Scoring…</div>';
        document.getElementById('clips').appendChild(card);
      }

      else if (d.type === 'result') {
        const ok  = d.approved;
        if (ok) approved++; else rejected++;
        updateStats();

        const card = document.getElementById('card-' + d.clip_id);
        if (!card) return;

        const color  = ok ? '#4ade80' : '#f87171';
        const cls    = ok ? 'approved' : 'rejected';
        const label  = ok ? '✅ Approved' : '❌ Rejected';
        const views  = (d.twitch_views || 0).toLocaleString();
        const cap    = d.winning_caption ? '<div class="clip-caption">' + d.winning_caption + '</div>' : '';

        card.className = 'clip-card ' + cls;
        card.innerHTML =
          '<div>' +
            '<div class="clip-title">' + (d.title || d.clip_id) + '</div>' +
            '<div class="clip-meta">' + d.streamer_name + ' · ' + views + ' views · ' + d.duration + 's</div>' +
            '<div class="score-wrap">' +
              '<div class="score-bg"><div class="score-fill" style="width:' + d.score + '%;background:' + color + '"></div></div>' +
              '<div class="score-label">Score: ' + d.score + '/100</div>' +
            '</div>' + cap +
          '</div>' +
          '<div class="badge ' + cls + '">' + label + '</div>';

        logEntry(d.clip_id + ' → ' + d.score + '/100 — ' + (ok ? 'APPROVED' : 'REJECTED'), ok ? 'ok' : 'warn');
      }

      else if (d.type === 'done') {
        logEntry('Done — ' + approved + '/' + total + ' approved', 'ok');
        es.close();
        btn.disabled    = false;
        btn.textContent = '▶ Run Again';
      }

      else if (d.type === 'error') {
        logEntry(d.message, 'error');
        es.close();
        btn.disabled    = false;
        btn.textContent = '▶ Run Scorer';
      }
    };

    es.onerror = () => {
      es.close();
      btn.disabled    = false;
      btn.textContent = '▶ Run Scorer';
      logEntry('Stream disconnected', 'error');
    };
  }

  // ── History tab ──────────────────────────────────────────────────
  function loadHistory() {
    const container = document.getElementById('history-clips');
    container.innerHTML = '<div id="history-empty" style="color:#444;font-size:.8rem;padding:20px 0">Loading...</div>';

    fetch('/api/clips').then(r => r.json()).then(data => {
      const clips = data.clips || [];
      if (!clips.length) {
        container.innerHTML = '<div id="history-empty" style="color:#444;font-size:.8rem;padding:20px 0">No scored clips yet. Run the scorer first.</div>';
        return;
      }

      container.innerHTML = '';
      clips.forEach(c => {
        const ok    = c.status === 'approved';
        const color = ok ? '#4ade80' : '#f87171';
        const cls   = ok ? 'approved' : 'rejected';
        const label = ok ? '✅ Approved' : '❌ Rejected';
        const score = c.swarm_score || 0;
        const cap   = c.winning_caption ? '<div class="clip-caption">' + c.winning_caption + '</div>' : '';
        const ts    = c.scored_at ? new Date(c.scored_at).toLocaleString() : '';

        const card = document.createElement('div');
        card.className = 'clip-card ' + cls;
        card.innerHTML =
          '<div>' +
            '<div class="clip-title">' + (c.title || c.clip_id) + '</div>' +
            '<div class="clip-meta">' + c.streamer_name + ' · scored ' + ts + '</div>' +
            '<div class="score-wrap">' +
              '<div class="score-bg"><div class="score-fill" style="width:' + score + '%;background:' + color + '"></div></div>' +
              '<div class="score-label">Score: ' + score + '/100</div>' +
            '</div>' + cap +
          '</div>' +
          '<div class="badge ' + cls + '">' + label + '</div>';
        container.appendChild(card);
      });
    }).catch(e => {
      container.innerHTML = '<div style="color:#f87171;font-size:.8rem">Failed to load clips: ' + e + '</div>';
    });
  }

  // ── Init ─────────────────────────────────────────────────────────
  loadStatus();
  setInterval(loadStatus, 30000);  // refresh status every 30s
</script>
</body>
</html>
"""


if __name__ == "__main__":
    print("\n🦈 SwarmScorer Dashboard")
    print("   http://localhost:3000\n")
    app.run(host="0.0.0.0", port=3000, debug=False)
