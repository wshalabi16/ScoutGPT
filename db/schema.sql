-- Enable pgvector
CREATE EXTENSION IF NOT EXISTS vector;

-- Accent-insensitive name search ("Modric" finds "Luka Modrić")
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Wyscout-style progression: reduce distance to goal by 30/15/10 METRES
-- within the own half / across halves / within the opponent's half.
-- Map StatsBomb's normalized 120x80 coordinates to an assumed 105x68 metre
-- reference pitch. This is an approximation, not an official Wyscout metric.
-- Source: https://dataglossary.wyscout.com/progressive_pass/
CREATE OR REPLACE FUNCTION is_progressive(x1 numeric, y1 numeric, x2 numeric, y2 numeric)
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN x1 IS NULL OR y1 IS NULL OR x2 IS NULL OR y2 IS NULL THEN false
        WHEN NOT (x1 BETWEEN 0 AND 120 AND x2 BETWEEN 0 AND 120
                  AND y1 BETWEEN 0 AND 80 AND y2 BETWEEN 0 AND 80) THEN false
        WHEN (x1 < 60) <> (x2 < 60) THEN d.start_dist - d.end_dist >= 15
        WHEN x1 < 60              THEN d.start_dist - d.end_dist >= 30
        ELSE                           d.start_dist - d.end_dist >= 10
    END
    FROM (SELECT sqrt(((120 - x1) * 105 / 120) ^ 2 + ((40 - y1) * 68 / 80) ^ 2) AS start_dist,
                 sqrt(((120 - x2) * 105 / 120) ^ 2 + ((40 - y2) * 68 / 80) ^ 2) AS end_dist) d
$$;

-- ────────────────────────────────────────────────────────────────
-- Core lookup tables
-- ────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS competitions (
    competition_id     INTEGER PRIMARY KEY,
    competition_name   TEXT NOT NULL,
    country_name       TEXT NOT NULL,
    competition_gender TEXT,     -- 'male' / 'female', from the StatsBomb catalog
    is_international   BOOLEAN
);

CREATE TABLE IF NOT EXISTS seasons (
    season_id   INTEGER PRIMARY KEY,
    season_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS competition_seasons (
    competition_id INTEGER REFERENCES competitions(competition_id),
    season_id      INTEGER REFERENCES seasons(season_id),
    PRIMARY KEY (competition_id, season_id)
);

CREATE TABLE IF NOT EXISTS teams (
    team_id   INTEGER PRIMARY KEY,
    team_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS players (
    player_id   INTEGER PRIMARY KEY,
    player_name TEXT NOT NULL,
    nickname    TEXT,
    country     TEXT
);

-- ────────────────────────────────────────────────────────────────
-- Match-level
-- ────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS matches (
    match_id       INTEGER PRIMARY KEY,
    competition_id INTEGER REFERENCES competitions(competition_id),
    season_id      INTEGER REFERENCES seasons(season_id),
    match_date     DATE,
    home_team_id   INTEGER REFERENCES teams(team_id),
    away_team_id   INTEGER REFERENCES teams(team_id),
    home_score     INTEGER,
    away_score     INTEGER,
    stage          TEXT
);

-- ────────────────────────────────────────────────────────────────
-- Raw events (one row per StatsBomb event)
-- ────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS events (
    event_id    UUID PRIMARY KEY,
    match_id    INTEGER REFERENCES matches(match_id),
    index       INTEGER,
    period      INTEGER,
    timestamp   TIME,
    minute      INTEGER,
    second      INTEGER,
    type        TEXT NOT NULL,
    player_id   INTEGER REFERENCES players(player_id),
    team_id     INTEGER REFERENCES teams(team_id),
    location_x  NUMERIC,
    location_y  NUMERIC,
    extra       JSONB          -- type-specific fields
);

-- ────────────────────────────────────────────────────────────────
-- Derived: per-player per-match stats
-- ────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS player_match_stats (
    player_id          INTEGER REFERENCES players(player_id),
    match_id           INTEGER REFERENCES matches(match_id),
    team_id            INTEGER REFERENCES teams(team_id),
    minutes_played     NUMERIC(7,2) DEFAULT 0,  -- elapsed playing time incl. stoppage, excl. breaks and shootout
    shots              INTEGER DEFAULT 0,
    shots_on_target    INTEGER DEFAULT 0,
    goals              INTEGER DEFAULT 0,
    xg                 NUMERIC(6,4) DEFAULT 0,
    passes_attempted   INTEGER DEFAULT 0,
    passes_completed   INTEGER DEFAULT 0,
    key_passes         INTEGER DEFAULT 0,
    dribbles_attempted INTEGER DEFAULT 0,
    dribbles_completed INTEGER DEFAULT 0,
    pressures          INTEGER DEFAULT 0,
    tackles            INTEGER DEFAULT 0,
    interceptions      INTEGER DEFAULT 0,
    progressive_passes  INTEGER DEFAULT 0,  -- completed open-play passes where is_progressive() holds
    progressive_carries INTEGER DEFAULT 0,  -- carries where is_progressive() holds
    PRIMARY KEY (player_id, match_id)
);

-- ────────────────────────────────────────────────────────────────
-- Derived: per-player per-tournament totals
-- ────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS player_tournament_stats (
    player_id          INTEGER REFERENCES players(player_id),
    competition_id     INTEGER REFERENCES competitions(competition_id),
    season_id          INTEGER REFERENCES seasons(season_id),
    team_id            INTEGER REFERENCES teams(team_id),
    matches_played     INTEGER DEFAULT 0,
    minutes_played     NUMERIC(7,2) DEFAULT 0,  -- elapsed playing time incl. stoppage, excl. breaks and shootout
    shots              INTEGER DEFAULT 0,
    shots_on_target    INTEGER DEFAULT 0,
    goals              INTEGER DEFAULT 0,
    xg                 NUMERIC(6,4) DEFAULT 0,
    passes_attempted   INTEGER DEFAULT 0,
    passes_completed   INTEGER DEFAULT 0,
    key_passes         INTEGER DEFAULT 0,
    dribbles_attempted INTEGER DEFAULT 0,
    dribbles_completed INTEGER DEFAULT 0,
    pressures          INTEGER DEFAULT 0,
    tackles            INTEGER DEFAULT 0,
    interceptions      INTEGER DEFAULT 0,
    progressive_passes  INTEGER DEFAULT 0,
    progressive_carries INTEGER DEFAULT 0,
    primary_position   TEXT,  -- StatsBomb position the player had for most of their events
    position_group     TEXT,  -- broad role used for like-for-like comparison (e.g. 'Centre-back')
    PRIMARY KEY (player_id, competition_id, season_id)
);

-- ────────────────────────────────────────────────────────────────
-- Player profiles for vector search
-- ────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS player_profiles (
    player_id          INTEGER REFERENCES players(player_id),
    competition_id     INTEGER REFERENCES competitions(competition_id),
    season_id          INTEGER REFERENCES seasons(season_id),
    profile_text       TEXT NOT NULL,           -- human-readable summary for embedding
    embedding          vector(1536),            -- text-embedding-3-small dimensions
    updated_at         TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (player_id, competition_id, season_id)
);

-- HNSW index for fast approximate nearest-neighbour search
CREATE INDEX IF NOT EXISTS player_profiles_embedding_idx
    ON player_profiles
    USING hnsw (embedding vector_cosine_ops);

-- Partial index to speed up lookups within a single competition/season
CREATE INDEX IF NOT EXISTS player_profiles_comp_season_idx
    ON player_profiles (competition_id, season_id);

-- ────────────────────────────────────────────────────────────────
-- Read-only role used by the SQL query tool
-- ────────────────────────────────────────────────────────────────

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'scout_readonly') THEN
        CREATE ROLE scout_readonly LOGIN PASSWORD 'readonly';
    END IF;
END $$;

-- Whatever the database is called (hosted Postgres defaults differ, e.g. Neon's neondb).
DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO scout_readonly', current_database());
END $$;
GRANT USAGE ON SCHEMA public TO scout_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO scout_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO scout_readonly;

-- ────────────────────────────────────────────────────────────────
-- Tournament loads, the ready-tournament view, and enforced scope
-- (kept identical to db/migrations/005_tournaments_and_scope.sql)
-- ────────────────────────────────────────────────────────────────

-- A tournament is only usable once every stage of its load has finished.
CREATE TABLE IF NOT EXISTS tournament_loads (
    competition_id   INTEGER NOT NULL,
    season_id        INTEGER NOT NULL,
    matches_expected INTEGER NOT NULL,
    matches_loaded   INTEGER NOT NULL DEFAULT 0,
    status           TEXT    NOT NULL CHECK (status IN ('loading', 'partial', 'ready', 'failed')),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (competition_id, season_id),
    FOREIGN KEY (competition_id, season_id)
        REFERENCES competition_seasons (competition_id, season_id)
);

-- Ready tournaments only. Owned by the table owner, so it lists every ready tournament
-- regardless of the caller's scope (the picker needs the full list); it exposes labels and counts only.
CREATE OR REPLACE VIEW tournaments AS
SELECT l.competition_id,
       l.season_id,
       c.competition_name,
       s.season_name,
       c.competition_name || ' ' || s.season_name AS label,
       c.competition_gender                        AS gender,
       COUNT(m.match_id)::int                      AS matches,
       MIN(m.match_date)                           AS first_match_date,
       MAX(m.match_date)                           AS last_match_date
FROM tournament_loads l
JOIN competitions c ON c.competition_id = l.competition_id
JOIN seasons      s ON s.season_id      = l.season_id
JOIN matches      m ON m.competition_id = l.competition_id AND m.season_id = l.season_id
WHERE l.status = 'ready'
GROUP BY l.competition_id, l.season_id, c.competition_name, s.season_name, c.competition_gender;

-- Scope is set per transaction by the web server with SET LOCAL scoutgpt.scope:
-- '<competition_id>:<season_id>' for one tournament, or 'all:male' / 'all:female'.
-- Unset means no rows (fail closed).
CREATE OR REPLACE FUNCTION in_scope(c integer, s integer) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1
        FROM tournament_loads l
        JOIN competitions comp ON comp.competition_id = l.competition_id
        WHERE l.competition_id = c AND l.season_id = s AND l.status = 'ready'
          AND (current_setting('scoutgpt.scope', true) = c || ':' || s
               OR current_setting('scoutgpt.scope', true) = 'all:' || comp.competition_gender)
    )
$$;

-- Row-level security applies to scout_readonly only; the owner (ingest) is unaffected.
ALTER TABLE matches                 ENABLE ROW LEVEL SECURITY;
ALTER TABLE player_tournament_stats ENABLE ROW LEVEL SECURITY;
ALTER TABLE player_profiles         ENABLE ROW LEVEL SECURITY;
ALTER TABLE player_match_stats      ENABLE ROW LEVEL SECURITY;
ALTER TABLE events                  ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS scoped_read ON matches;
DROP POLICY IF EXISTS scoped_read ON player_tournament_stats;
DROP POLICY IF EXISTS scoped_read ON player_profiles;
DROP POLICY IF EXISTS scoped_read ON player_match_stats;
DROP POLICY IF EXISTS scoped_read ON events;

CREATE POLICY scoped_read ON matches FOR SELECT TO scout_readonly
    USING (in_scope(competition_id, season_id));
CREATE POLICY scoped_read ON player_tournament_stats FOR SELECT TO scout_readonly
    USING (in_scope(competition_id, season_id));
CREATE POLICY scoped_read ON player_profiles FOR SELECT TO scout_readonly
    USING (in_scope(competition_id, season_id));
-- These inherit the matches policy through the subquery.
CREATE POLICY scoped_read ON player_match_stats FOR SELECT TO scout_readonly
    USING (match_id IN (SELECT match_id FROM matches));
CREATE POLICY scoped_read ON events FOR SELECT TO scout_readonly
    USING (match_id IN (SELECT match_id FROM matches));

GRANT SELECT ON tournaments, tournament_loads TO scout_readonly;

-- Direct player/team lookups also inherit scope (migration 006).
ALTER TABLE players ENABLE ROW LEVEL SECURITY;
ALTER TABLE teams   ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS scoped_read ON players;
DROP POLICY IF EXISTS scoped_read ON teams;

CREATE POLICY scoped_read ON players FOR SELECT TO scout_readonly
    USING (player_id IN (SELECT player_id FROM player_tournament_stats));
CREATE POLICY scoped_read ON teams FOR SELECT TO scout_readonly
    USING (team_id IN (
        SELECT home_team_id FROM matches
        UNION
        SELECT away_team_id FROM matches
    ));

-- Only the server's SET LOCAL may choose a scope: SQL-executing functions such as
-- query_to_xml() could otherwise call set_config() mid-query (migration 007).
-- Execute is granted to PUBLIC by default, so it must be revoked there, not just from the role.
-- Hosts without a real superuser (e.g. Neon) cannot revoke built-in functions; deploy_snapshot.sh
-- then passes -v skip_set_config_revoke=1 and the app's SQL function allowlist is the guard.
\if :{?skip_set_config_revoke}
\echo 'Skipping the set_config revoke: this host does not allow it (see db/deploy_snapshot.sh).'
\else
REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC, scout_readonly;
\endif
