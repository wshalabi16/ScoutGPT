-- Apply scope to direct name/roster queries as well as statistics. No data is changed.
-- The tournament catalog remains globally readable so the picker can list ready scopes.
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
