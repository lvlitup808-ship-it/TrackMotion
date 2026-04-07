"""
server.py — SwarmScorer local dashboard
Run: python server.py
Open: http://localhost:3000
"""

import time
import json
import threading
from flask import Flask, Response, render_template_string

from agents.swarm_scorer import SwarmScorerAgent
from unittest.mock import MagicMock

app = Flask(__name__)

# ── Mock MiroShark so it works without the real server ──────────────

MOCK_REPORTS = [
    {
        "id": "sim_001",
        "sentiment": {"positive": 0.78, "negative": 0.10, "neutral": 0.12, "overall": "positive"},
        "engagement": {"viral_potential": 0.82, "share_intent": 0.71, "discussion_volume": 0.65, "opinion_shift": 0.40},
        "posts": [
            {"content": "bro literally said that with full confidence 💀"},
            {"content": "i replayed this 6 times"},
            {"content": "the chat reaction makes it even better lmao"},
        ],
    },
    {
        "id": "sim_002",
        "sentiment": {"positive": 0.45, "negative": 0.35, "neutral": 0.20, "overall": "mixed"},
        "engagement": {"viral_potential": 0.38, "share_intent": 0.29, "discussion_volume": 0.50, "opinion_shift": 0.60},
        "posts": [
            {"content": "mid clip honestly"},
            {"content": "seen better from this streamer"},
        ],
    },
    {
        "id": "sim_003",
        "sentiment": {"positive": 0.91, "negative": 0.04, "neutral": 0.05, "overall": "very positive"},
        "engagement": {"viral_potential": 0.95, "share_intent": 0.88, "discussion_volume": 0.80, "opinion_shift": 0.20},
        "posts": [
            {"content": "this is genuinely top 5 clips of the year"},
            {"content": "crying laughing rn 😭😭😭"},
            {"content": "clipped and sent to everyone i know"},
        ],
    },
]

TEST_CLIPS = [
    {
        "clip_id": "clip_001",
        "streamer_name": "xQc",
        "title": "xQc rage quits then immediately comes back",
        "duration": 28,
        "twitch_views": 42000,
        "source": "twitch",
        "transcript": "I'm done. I'm actually done this time. [leaves] [returns 4 seconds later] okay one more game.",
        "suggested_caption": "mans said one more game 💀",
        "context": "Viewer clip from a 14-hour stream",
    },
    {
        "clip_id": "clip_002",
        "streamer_name": "Mizkif",
        "title": "Mizkif falls asleep mid-sentence on stream",
        "duration": 35,
        "twitch_views": 11000,
        "source": "twitch",
        "transcript": "So I was just thinking about how we could— [snoring]",
        "suggested_caption": "stream ended differently than expected",
        "context": "Late night stream, 3am",
    },
    {
        "clip_id": "clip_003",
        "streamer_name": "Kai Cenat",
        "title": "Kai Cenat breaks own hype record live",
        "duration": 60,
        "twitch_views": 210000,
        "source": "twitch",
        "transcript": "CHAT. CHAT LOOK AT THE NUMBERS. WE JUST BROKE IT. WE ACTUALLY BROKE IT BRO.",
        "suggested_caption": "historic moment on stream 🏆",
        "context": "Record-breaking subathon moment",
    },
]

_report_index = 0

def make_mock_client(report_idx):
    client = MagicMock()
    client.health_check.return_value = True
    client.upload_document.return_value = f"doc_mock_{report_idx:03d}"
    client.create_simulation.return_value = f"sim_mock_{report_idx:03d}"
    client.start_simulation.return_value = True
    client.poll_until_complete.return_value = True
    client.get_report.return_value = MOCK_REPORTS[report_idx % len(MOCK_REPORTS)]
    return client


# ── SSE event stream ────────────────────────────────────────────────

def score_clips_stream():
    """Generator that yields SSE events as each clip is scored."""
    scorer = SwarmScorerAgent()

    yield f"data: {json.dumps({'type': 'start', 'total': len(TEST_CLIPS)})}\n\n"

    results = []
    for i, clip in enumerate(TEST_CLIPS):
        yield f"data: {json.dumps({'type': 'scoring', 'clip_id': clip['clip_id'], 'streamer': clip['streamer_name'], 'title': clip['title']})}\n\n"
        time.sleep(1.2)  # simulate network latency

        scorer.miroshark = make_mock_client(i)
        result = scorer._score_single_clip(clip)
        results.append(result)

        yield f"data: {json.dumps({'type': 'result', **result})}\n\n"
        time.sleep(0.5)

    approved = sum(1 for r in results if r.get("approved"))
    yield f"data: {json.dumps({'type': 'done', 'approved': approved, 'total': len(results)})}\n\n"


@app.route("/stream")
def stream():
    return Response(score_clips_stream(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ── Dashboard HTML ───────────────────────────────────────────────────

DASHBOARD = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>SwarmScorer — MiroShark Dashboard</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: #0d0d0f;
      color: #e8e8e8;
      font-family: 'SF Mono', 'Fira Code', monospace;
      min-height: 100vh;
      padding: 32px 24px;
    }
    header {
      display: flex;
      align-items: center;
      gap: 14px;
      margin-bottom: 36px;
    }
    header .shark { font-size: 2rem; }
    header h1 { font-size: 1.3rem; font-weight: 700; color: #fff; letter-spacing: 0.04em; }
    header p  { font-size: 0.75rem; color: #666; margin-top: 3px; }

    .stats {
      display: flex;
      gap: 16px;
      margin-bottom: 32px;
    }
    .stat {
      background: #17171a;
      border: 1px solid #2a2a2e;
      border-radius: 10px;
      padding: 16px 24px;
      min-width: 120px;
    }
    .stat .label { font-size: 0.65rem; color: #555; text-transform: uppercase; letter-spacing: 0.08em; }
    .stat .value { font-size: 1.8rem; font-weight: 700; color: #fff; margin-top: 4px; }
    .stat.green .value { color: #4ade80; }
    .stat.red   .value { color: #f87171; }

    #run-btn {
      background: #7c3aed;
      color: #fff;
      border: none;
      border-radius: 8px;
      padding: 10px 22px;
      font-size: 0.85rem;
      font-family: inherit;
      cursor: pointer;
      margin-bottom: 28px;
      letter-spacing: 0.04em;
      transition: background 0.2s;
    }
    #run-btn:hover { background: #6d28d9; }
    #run-btn:disabled { background: #2a2a2e; color: #555; cursor: not-allowed; }

    .clips { display: flex; flex-direction: column; gap: 14px; }

    .clip-card {
      background: #17171a;
      border: 1px solid #2a2a2e;
      border-radius: 12px;
      padding: 18px 22px;
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 8px;
      align-items: center;
      animation: fadeIn 0.3s ease;
    }
    @keyframes fadeIn { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }

    .clip-card.scoring { border-color: #7c3aed44; background: #1a1525; }
    .clip-card.approved { border-color: #4ade8044; }
    .clip-card.rejected { border-color: #f8717144; }

    .clip-title { font-size: 0.88rem; color: #fff; font-weight: 600; }
    .clip-meta  { font-size: 0.72rem; color: #555; margin-top: 3px; }
    .clip-caption {
      font-size: 0.78rem;
      color: #a78bfa;
      margin-top: 8px;
      font-style: italic;
    }
    .clip-caption::before { content: '💬 '; }

    .badge {
      font-size: 0.72rem;
      font-weight: 700;
      padding: 4px 12px;
      border-radius: 20px;
      text-align: center;
      min-width: 90px;
    }
    .badge.approved { background: #14532d; color: #4ade80; }
    .badge.rejected { background: #450a0a; color: #f87171; }
    .badge.scoring  { background: #2e1065; color: #a78bfa; }

    .score-bar-wrap { margin-top: 10px; }
    .score-bar-bg {
      height: 4px;
      background: #2a2a2e;
      border-radius: 4px;
      overflow: hidden;
    }
    .score-bar-fill {
      height: 100%;
      border-radius: 4px;
      transition: width 0.6s ease;
    }
    .score-label { font-size: 0.65rem; color: #555; margin-top: 4px; }

    .pulse { animation: pulse 1.2s ease-in-out infinite; }
    @keyframes pulse { 0%,100% { opacity:1; } 50% { opacity:0.4; } }

    #log {
      margin-top: 32px;
      background: #111113;
      border: 1px solid #1e1e22;
      border-radius: 10px;
      padding: 16px;
      font-size: 0.72rem;
      color: #555;
      max-height: 180px;
      overflow-y: auto;
    }
    #log .entry { padding: 2px 0; }
    #log .entry.info  { color: #7c7c8a; }
    #log .entry.ok    { color: #4ade80; }
    #log .entry.warn  { color: #f59e0b; }
    #log .entry.error { color: #f87171; }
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

<div class="stats">
  <div class="stat"><div class="label">Total</div><div class="value" id="s-total">—</div></div>
  <div class="stat green"><div class="label">Approved</div><div class="value" id="s-approved">—</div></div>
  <div class="stat red"><div class="label">Rejected</div><div class="value" id="s-rejected">—</div></div>
  <div class="stat"><div class="label">Threshold</div><div class="value">60</div></div>
</div>

<button id="run-btn" onclick="runScorer()">▶ Run Scorer</button>

<div class="clips" id="clips"></div>

<div id="log"></div>

<script>
  let approved = 0, rejected = 0, total = 0;

  function logEntry(msg, type = 'info') {
    const log = document.getElementById('log');
    const d = document.createElement('div');
    d.className = `entry ${type}`;
    const ts = new Date().toLocaleTimeString('en-US', {hour12: false});
    d.textContent = `[${ts}] ${msg}`;
    log.prepend(d);
  }

  function updateStats() {
    document.getElementById('s-total').textContent = total;
    document.getElementById('s-approved').textContent = approved;
    document.getElementById('s-rejected').textContent = rejected;
  }

  function runScorer() {
    const btn = document.getElementById('run-btn');
    btn.disabled = true;
    btn.textContent = '⏳ Scoring...';
    document.getElementById('clips').innerHTML = '';
    document.getElementById('log').innerHTML = '';
    approved = rejected = total = 0;
    updateStats();

    const es = new EventSource('/stream');

    es.onmessage = (e) => {
      const d = JSON.parse(e.data);

      if (d.type === 'start') {
        total = d.total;
        updateStats();
        logEntry(`Starting swarm scoring for ${d.total} clips`);
      }

      else if (d.type === 'scoring') {
        logEntry(`Scoring ${d.clip_id} — ${d.streamer}...`);
        const card = document.createElement('div');
        card.className = 'clip-card scoring';
        card.id = `card-${d.clip_id}`;
        card.innerHTML = `
          <div>
            <div class="clip-title">${d.title}</div>
            <div class="clip-meta">${d.streamer} · running simulation...</div>
          </div>
          <div class="badge scoring pulse">Scoring…</div>
        `;
        document.getElementById('clips').appendChild(card);
      }

      else if (d.type === 'result') {
        const isApproved = d.approved;
        if (isApproved) approved++; else rejected++;
        updateStats();

        const card = document.getElementById(`card-${d.clip_id}`);
        if (!card) return;

        const barColor = isApproved ? '#4ade80' : '#f87171';
        const statusClass = isApproved ? 'approved' : 'rejected';
        const statusText = isApproved ? '✅ Approved' : '❌ Rejected';

        card.className = `clip-card ${statusClass}`;
        card.innerHTML = `
          <div>
            <div class="clip-title">${d.title || d.clip_id}</div>
            <div class="clip-meta">${d.streamer_name} · ${(d.twitch_views || 0).toLocaleString()} views · ${d.duration}s</div>
            <div class="score-bar-wrap">
              <div class="score-bar-bg">
                <div class="score-bar-fill" style="width:${d.score}%; background:${barColor}"></div>
              </div>
              <div class="score-label">Score: ${d.score}/100</div>
            </div>
            ${d.winning_caption ? `<div class="clip-caption">${d.winning_caption}</div>` : ''}
          </div>
          <div class="badge ${statusClass}">${statusText}</div>
        `;

        logEntry(`${d.clip_id} → ${d.score}/100 — ${isApproved ? 'APPROVED' : 'REJECTED'}`, isApproved ? 'ok' : 'warn');
      }

      else if (d.type === 'done') {
        logEntry(`Done — ${d.approved}/${d.total} approved`, 'ok');
        es.close();
        btn.disabled = false;
        btn.textContent = '▶ Run Again';
      }
    };

    es.onerror = () => {
      es.close();
      btn.disabled = false;
      btn.textContent = '▶ Run Scorer';
      logEntry('Stream error — check server', 'error');
    };
  }
</script>
</body>
</html>
"""

@app.route("/")
def index():
    return render_template_string(DASHBOARD)


if __name__ == "__main__":
    print("\n🦈 SwarmScorer Dashboard")
    print("   http://localhost:3000\n")
    app.run(host="0.0.0.0", port=3000, debug=False)
