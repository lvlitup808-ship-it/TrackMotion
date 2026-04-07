-- ─────────────────────────────────────────────────────────────────
-- SwarmScorer — Supabase Schema
-- Run this in your Supabase SQL editor to set up the required tables.
-- ─────────────────────────────────────────────────────────────────

-- Enable UUID extension (already enabled by default in Supabase)
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ─────────────────────────────────────────────────────────────────
-- clip_candidates
-- Stores every clip that has been ingested and/or scored.
-- ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS clip_candidates (
    -- Identity
    clip_id             TEXT PRIMARY KEY,
    streamer_name       TEXT NOT NULL,
    title               TEXT,
    source              TEXT NOT NULL DEFAULT 'twitch',

    -- Clip metadata
    duration            INTEGER,
    twitch_views        INTEGER DEFAULT 0,
    twitch_url          TEXT,
    thumbnail_url       TEXT,
    language            TEXT DEFAULT 'en',
    created_at_source   TIMESTAMPTZ,   -- when the clip was created on Twitch

    -- Transcript & context (fed to MiroShark)
    transcript          TEXT,
    context             TEXT,
    suggested_caption   TEXT,

    -- Pipeline status
    status              TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'scoring', 'approved', 'rejected', 'error')),

    -- Swarm scoring results
    swarm_score         INTEGER DEFAULT 0 CHECK (swarm_score BETWEEN 0 AND 100),
    winning_caption     TEXT,
    miroshark_sim_id    TEXT,
    miroshark_doc_id    TEXT,
    scoring_elapsed_s   REAL,

    -- Sentiment breakdown (stored as JSONB)
    sentiment           JSONB,
    engagement_signals  JSONB,
    top_reactions       JSONB,

    -- Timestamps
    ingested_at         TIMESTAMPTZ DEFAULT NOW(),
    scored_at           TIMESTAMPTZ,
    posted_at           TIMESTAMPTZ
);

-- Indexes for common query patterns
CREATE INDEX IF NOT EXISTS idx_clip_candidates_status
    ON clip_candidates (status);

CREATE INDEX IF NOT EXISTS idx_clip_candidates_streamer
    ON clip_candidates (streamer_name);

CREATE INDEX IF NOT EXISTS idx_clip_candidates_score
    ON clip_candidates (swarm_score DESC);

CREATE INDEX IF NOT EXISTS idx_clip_candidates_ingested
    ON clip_candidates (ingested_at DESC);

-- ─────────────────────────────────────────────────────────────────
-- scoring_runs
-- Audit log of each time the pipeline ran.
-- ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS scoring_runs (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    started_at      TIMESTAMPTZ DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    total_clips     INTEGER DEFAULT 0,
    approved_clips  INTEGER DEFAULT 0,
    rejected_clips  INTEGER DEFAULT 0,
    elapsed_s       REAL,
    error           TEXT,
    triggered_by    TEXT DEFAULT 'manual'   -- 'manual' | 'schedule' | 'api'
);

-- ─────────────────────────────────────────────────────────────────
-- Row Level Security
-- Disable RLS for service role (backend uses service role key).
-- Enable for anon role if you expose a public API.
-- ─────────────────────────────────────────────────────────────────
ALTER TABLE clip_candidates ENABLE ROW LEVEL SECURITY;
ALTER TABLE scoring_runs    ENABLE ROW LEVEL SECURITY;

-- Allow service role full access (your backend uses this)
CREATE POLICY "service_role_all_clip_candidates"
    ON clip_candidates FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

CREATE POLICY "service_role_all_scoring_runs"
    ON scoring_runs FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);
