-- Multi-tournament support: load tracking, a ready-tournament view, and database-enforced
-- scope for the read-only role used by the chat. Fresh databases get this from schema.sql.
-- Safe to re-run.

ALTER TABLE competitions
    ADD COLUMN IF NOT EXISTS competition_gender TEXT,
    ADD COLUMN IF NOT EXISTS is_international  BOOLEAN;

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
