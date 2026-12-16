"""
Integrity checks for every tournament marked ready. Opt in with SCOUTGPT_TEST_DATABASE_URL.
Read-only. Each check runs per tournament and reports every failing tournament at once.
"""

import os

import psycopg
import pytest
from psycopg.sql import SQL, Literal

URL = os.environ.get("SCOUTGPT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Set SCOUTGPT_TEST_DATABASE_URL to check loaded data.")

# Stored minutes are rounded to 0.01 per player; a team-match sums ~11-16 players.
MINUTES_TOLERANCE = 0.1

# Top scorers (goals excl. own goals and shootouts) as published for each tournament.
KNOWN_TOP_SCORERS = {
    "43:3": (6, ["Kane"]),
    "55:43": (5, ["Cristiano Ronaldo", "Schick"]),
    "43:106": (8, ["Mbappé"]),
    "1267:107": (5, ["Nsue"]),
    "55:282": (3, ["Kane", "Musiala", "Olmo", "Mikautadze", "Schranz", "Gakpo"]),
    "223:282": (5, ["Lautaro"]),
    "72:30": (6, ["White", "Morgan", "Rapinoe"]),
    "53:106": (6, ["Mead", "Popp"]),
    "72:107": (5, ["Miyazawa"]),
    "53:315": (4, ["Esther"]),  # Golden Boot; also matches evals/truth.py on the raw data
}


@pytest.fixture(scope="module")
def db():
    with psycopg.connect(URL, options="-c default_transaction_read_only=on") as conn:
        yield conn


def query(conn, key, sql, params=()):
    """Runs `sql` inside the tournament's scope, so it also works as the row-level-security role.
    That role cannot call set_config(); SET takes no bind parameters, so the key is quoted client-side."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(SQL("SET LOCAL scoutgpt.scope = {}").format(Literal(key)))
        cur.execute(sql, params)
        return cur.fetchall()


@pytest.fixture(scope="module")
def tournaments(db):
    with db.cursor() as cur:
        cur.execute("SELECT competition_id, season_id, label FROM tournaments ORDER BY last_match_date")
        rows = [(f"{c}:{s}", c, s, label) for c, s, label in cur.fetchall()]
    db.commit()
    assert rows, "No tournament is ready."
    return rows


@pytest.fixture(scope="module")
def events(db):
    """Checks that recompute from raw events skip on deployments and the CI snapshot, which have none."""
    with db.cursor() as cur:
        cur.execute("SELECT to_regclass('public.events') IS NOT NULL")
        present = cur.fetchone()[0]
    db.commit()
    if not present:
        pytest.skip("No raw events table (snapshot or deployment database).")


def check_each(tournaments, check):
    failures = [f"{label}: {problem}" for key, c, s, label in tournaments if (problem := check(key, c, s))]
    assert not failures, "\n".join(failures)


def test_load_status_complete(db, tournaments):
    def check(key, c, s):
        (expected, loaded), = query(db, key, """
            SELECT matches_expected, matches_loaded FROM tournament_loads
            WHERE competition_id = %s AND season_id = %s""", (c, s))
        return None if expected == loaded else f"{loaded}/{expected} matches loaded"
    check_each(tournaments, check)


@pytest.mark.usefixtures("events")
def test_goals_reconcile_with_final_scores(db, tournaments):
    def check(key, c, s):
        (scores, own_goals, credited), = query(db, key, """
            SELECT (SELECT SUM(home_score + away_score) FROM matches WHERE competition_id = %(c)s AND season_id = %(s)s),
                   (SELECT COUNT(*) FROM events e JOIN matches m USING (match_id)
                    WHERE m.competition_id = %(c)s AND m.season_id = %(s)s AND e.type = 'Own Goal For'),
                   (SELECT SUM(goals) FROM player_tournament_stats WHERE competition_id = %(c)s AND season_id = %(s)s)
            """, {"c": c, "s": s})
        return None if scores - own_goals == credited else f"scores {scores} - own goals {own_goals} != credited {credited}"
    check_each(tournaments, check)


@pytest.mark.usefixtures("events")
def test_team_minutes_match_eleven_players_minus_dismissals(db, tournaments):
    # Independent of minutes.py: match length from per-period timestamps, minus the time each
    # team played short after a red card or a permanent injury exit (no later 'Player On').
    sql = """
        WITH ev AS (
            SELECT e.match_id, e.team_id, e.player_id, e.type, e.index, e.period,
                   EXTRACT(EPOCH FROM e.timestamp)::numeric AS t, e.extra
            FROM events e JOIN matches m USING (match_id)
            WHERE m.competition_id = %(c)s AND m.season_id = %(s)s AND e.period <= 4
        ),
        periods AS (SELECT match_id, period, MAX(t) AS len FROM ev GROUP BY match_id, period),
        offsets AS (
            SELECT match_id, period,
                   COALESCE(SUM(len) OVER (PARTITION BY match_id ORDER BY period
                            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS start_s,
                   SUM(len) OVER (PARTITION BY match_id) AS match_s
            FROM periods
        ),
        match_len AS (SELECT DISTINCT match_id, match_s / 60 AS match_min FROM offsets),
        -- The few hundred cards and on/off events, so the "no later Player On" lookup stays small
        -- whatever join plan the planner picks (row-level security hides its row estimates).
        changes AS MATERIALIZED (
            SELECT match_id, team_id, player_id, type, index, period, t,
                   COALESCE(extra->>'foul_committed_card', extra->>'bad_behaviour_card') AS card
            FROM ev
            WHERE type IN ('Player Off', 'Player On', 'Substitution')
               OR COALESCE(extra->>'foul_committed_card', extra->>'bad_behaviour_card') IN ('Red Card', 'Second Yellow')
        ),
        exits AS (
            SELECT c.match_id, c.team_id, c.player_id, MIN(o.start_s + c.t) / 60 AS at_min
            FROM changes c JOIN offsets o USING (match_id, period)
            JOIN player_match_stats pms
              ON pms.match_id = c.match_id AND pms.player_id = c.player_id AND pms.minutes_played > 0
            WHERE (c.card IN ('Red Card', 'Second Yellow') AND NOT EXISTS (
                      SELECT 1 FROM changes r WHERE r.match_id = c.match_id AND r.player_id = c.player_id
                        AND r.type = 'Substitution' AND r.index < c.index))
               OR (c.type = 'Player Off' AND NOT EXISTS (
                      SELECT 1 FROM changes r WHERE r.match_id = c.match_id AND r.player_id = c.player_id
                        AND r.type IN ('Player On', 'Substitution') AND r.index > c.index))
            GROUP BY c.match_id, c.team_id, c.player_id
        ),
        teams_in_match AS (
            SELECT match_id, home_team_id AS team_id FROM matches WHERE competition_id = %(c)s AND season_id = %(s)s
            UNION ALL
            SELECT match_id, away_team_id FROM matches WHERE competition_id = %(c)s AND season_id = %(s)s
        ),
        expected AS (
            SELECT tm.match_id, tm.team_id,
                   11 * ml.match_min - COALESCE(SUM(ml.match_min - x.at_min), 0) AS expected_min
            FROM teams_in_match tm
            JOIN match_len ml USING (match_id)
            LEFT JOIN exits x ON x.match_id = tm.match_id AND x.team_id = tm.team_id
            GROUP BY tm.match_id, tm.team_id, ml.match_min
        ),
        actual AS (
            SELECT match_id, team_id, SUM(minutes_played) AS actual_min
            FROM player_match_stats GROUP BY match_id, team_id
        )
        SELECT e.match_id, e.team_id, ROUND(e.expected_min, 2), ROUND(a.actual_min, 2)
        FROM expected e LEFT JOIN actual a USING (match_id, team_id)
        WHERE a.actual_min IS NULL OR ABS(e.expected_min - a.actual_min) > %(tol)s
    """

    def check(key, c, s):
        bad = query(db, key, sql, {"c": c, "s": s, "tol": MINUTES_TOLERANCE})
        return None if not bad else f"{len(bad)} team-matches off (match, team, expected, actual): {bad[:5]}"
    check_each(tournaments, check)


def test_matches_played_counts_only_matches_on_the_pitch(db, tournaments):
    # A bench booking creates a 0-minute match row; it must not count as a match played.
    def check(key, c, s):
        (wrong,), = query(db, key, """
            SELECT COUNT(*) FROM player_tournament_stats s
            WHERE s.competition_id = %(c)s AND s.season_id = %(s)s
              AND s.matches_played <> (
                  SELECT COUNT(*) FROM player_match_stats pms JOIN matches m USING (match_id)
                  WHERE pms.player_id = s.player_id AND m.competition_id = %(c)s AND m.season_id = %(s)s
                    AND pms.minutes_played > 0)""", {"c": c, "s": s})
        return None if wrong == 0 else f"{wrong} players with matches_played including 0-minute matches"
    check_each(tournaments, check)


def test_regular_players_have_a_position_group(db, tournaments):
    def check(key, c, s):
        missing = query(db, key, """
            SELECT primary_position, COUNT(*) FROM player_tournament_stats
            WHERE competition_id = %s AND season_id = %s AND minutes_played >= 90 AND position_group IS NULL
            GROUP BY primary_position""", (c, s))
        return None if not missing else f"unmapped positions: {missing}"
    check_each(tournaments, check)


def test_every_eligible_player_has_a_profile(db, tournaments):
    def check(key, c, s):
        (missing, unexpected), = query(db, key, """
            WITH eligible AS (
                SELECT player_id, competition_id, season_id FROM player_tournament_stats
                WHERE competition_id = %(c)s AND season_id = %(s)s
                  AND minutes_played >= 180 AND position_group IS NOT NULL
            ), profiles AS (
                SELECT player_id, competition_id, season_id, embedding, profile_text FROM player_profiles
                WHERE competition_id = %(c)s AND season_id = %(s)s
            )
            SELECT (SELECT COUNT(*) FROM eligible e LEFT JOIN profiles p
                      USING (player_id, competition_id, season_id)
                    WHERE p.player_id IS NULL OR p.embedding IS NULL OR btrim(p.profile_text) = ''),
                   (SELECT COUNT(*) FROM profiles p LEFT JOIN eligible e
                      USING (player_id, competition_id, season_id) WHERE e.player_id IS NULL)
            """, {"c": c, "s": s})
        return None if missing == unexpected == 0 else f"{missing} missing/invalid profiles, {unexpected} ineligible profiles"
    check_each(tournaments, check)


def test_top_scorers_match_published_records(db, tournaments):
    def check(key, c, s):
        if key not in KNOWN_TOP_SCORERS:
            return None
        goals, names = KNOWN_TOP_SCORERS[key]
        rows = query(db, key, """
            SELECT p.player_name, s.goals FROM player_tournament_stats s JOIN players p USING (player_id)
            WHERE s.competition_id = %s AND s.season_id = %s
              AND s.goals = (SELECT MAX(goals) FROM player_tournament_stats WHERE competition_id = %s AND season_id = %s)
            """, (c, s, c, s))
        top_goals = rows[0][1] if rows else None
        missing = [n for n in names if not any(n in name for name, _ in rows)]
        if top_goals != goals or missing:
            return f"expected {goals} goals for {names}, got {rows}"
        return None
    check_each(tournaments, check)
