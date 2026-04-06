"""
demo_scorer.py — runs SwarmScorerAgent against a mock MiroShark server.
Simulates the full pipeline: upload → simulate → poll → report → score.
"""
from unittest.mock import patch, MagicMock
from agents.swarm_scorer import SwarmScorerAgent

MOCK_REPORT = {
    "id": "sim_mock_001",
    "status": "completed",
    "sentiment": {
        "positive": 0.78,
        "negative": 0.10,
        "neutral": 0.12,
        "overall": "positive",
    },
    "engagement": {
        "viral_potential": 0.82,
        "share_intent": 0.71,
        "discussion_volume": 0.65,
        "opinion_shift": 0.40,
    },
    "posts": [
        {"content": "bro literally said that with full confidence 💀"},
        {"content": "i replayed this 6 times"},
        {"content": "the chat reaction makes it even better lmao"},
        {"content": "clip of the year no contest"},
        {"content": "ok but why did he think that was gonna work"},
    ],
}

TEST_CLIPS = [
    {
        "clip_id": "clip_001",
        "streamer_name": "xQc",
        "title": "xQc rage quits then immediately comes back",
        "duration": 28,
        "twitch_views": 42000,
        "source": "twitch",
        "transcript": (
            "I'm done. I'm actually done this time. [leaves] "
            "[returns 4 seconds later] okay one more game."
        ),
        "suggested_caption": "mans said one more game 💀",
        "context": "Viewer clip from a 14-hour stream",
    },
    {
        "clip_id": "clip_002",
        "streamer_name": "Pokimane",
        "title": "Pokimane reacts to fan art live",
        "duration": 45,
        "twitch_views": 18000,
        "source": "twitch",
        "transcript": (
            "Wait, is this... oh my god. Chat did you see this? "
            "This is incredible. Someone made this TODAY?"
        ),
        "suggested_caption": "she actually cried 🥹",
        "context": "Surprise fan art reveal during Just Chatting",
    },
]


def make_mock_client():
    client = MagicMock()
    client.health_check.return_value = True
    client.upload_document.return_value = "doc_mock_abc"
    client.create_simulation.return_value = "sim_mock_001"
    client.start_simulation.return_value = True
    client.poll_until_complete.return_value = True
    client.get_report.return_value = MOCK_REPORT
    return client


if __name__ == "__main__":
    print("\n" + "═" * 60)
    print("  SWARM SCORER — DEMO RUN (mock MiroShark)")
    print("═" * 60 + "\n")

    scorer = SwarmScorerAgent()
    scorer.miroshark = make_mock_client()  # inject mock

    output = scorer.run({"clips": TEST_CLIPS})

    print("\n" + "═" * 60)
    print("  FINAL RESULTS")
    print("═" * 60)
    for clip in output["clips"]:
        status = "✅ APPROVED" if clip["approved"] else "❌ REJECTED"
        print(f"\n  {status}  [{clip['clip_id']}] {clip['streamer_name']}")
        print(f"  Score:   {clip['score']}/100")
        print(f"  Caption: {clip['winning_caption']}")

    print(f"\n  Total: {output['approved']}/{output['total']} approved")
    print(f"  Scored at: {output['scored_at']}\n")
