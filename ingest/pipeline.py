"""
StatsBomb → Postgres ingest pipeline.

statsbombpy.sb.matches() returns a flattened DataFrame:
  - home_team / away_team  → team name strings
  - home_team_id / away_team_id → integer IDs
statsbombpy.sb.events() returns a flattened DataFrame:
  - player_id  → integer ID (NaN when no player attached to event)
  - player     → display name string (not player_name)
  - team_id    → integer ID
  - type       → event type name string
  - location   → Python list [x, y] or NaN when absent

Usage as a CLI:
  python pipeline.py --competition_id 43 --season_id 3   # one tournament (2018 World Cup)
  python pipeline.py --all --gender male                 # every men's tournament in TOURNAMENTS
  python pipeline.py --all --reaggregate                 # rebuild stats + profiles from stored events
"""

import argparse
import math
import os
import warnings
from collections import defaultdict

import numpy as np
import psycopg
import psycopg.types.json
from dotenv import load_dotenv
from minutes import compute_appearances, seconds_played
from statsbombpy import sb
from tqdm import tqdm

load_dotenv()  # must run before any os.environ reads, including embeddings.py

# statsbombpy warns on every request when no paid-API credentials are set; open data is intended.
warnings.filterwarnings("ignore", message="credentials were not supplied")

DATABASE_URL = os.environ["DATABASE_URL"]

# Every complete international tournament in StatsBomb open data: all matches, every team's
# full run. Older World Cups (1958-1990) and recent club seasons are partial and excluded.
TOURNAMENTS = [
    # (competition_id, season_id, gender, name)
    (43, 3, "male", "FIFA World Cup 2018"),
    (55, 43, "male", "UEFA Euro 2020"),
    (43, 106, "male", "FIFA World Cup 2022"),
    (1267, 107, "male", "African Cup of Nations 2023"),
    (55, 282, "male", "UEFA Euro 2024"),
    (223, 282, "male", "Copa America 2024"),
    (72, 30, "female", "Women's World Cup 2019"),
    (53, 106, "female", "UEFA Women's Euro 2022"),
    (72, 107, "female", "Women's World Cup 2023"),
    (53, 315, "female", "UEFA Women's Euro 2025"),
]


# ─────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────


def get_conn() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL)


def _nan_to_none(v):
    """Convert pandas NaN / numpy NaN to None; leave everything else alone."""
    if v is None:
        return None
    try:
        if math.isnan(v):
            return None
    except TypeError:
        pass
    return v


def _json_safe(v):
    """
    Recursively convert a value into valid JSON, or None if it is missing.
    NaN/inf are not valid JSON, so they become None at any depth.
    """
    if isinstance(v, np.generic):
        v = v.item()
    if v is None:
        return None
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, dict):
        cleaned = {str(k): _json_safe(x) for k, x in v.items()}
        return {k: x for k, x in cleaned.items() if x is not None}
    if isinstance(v, (list, tuple, np.ndarray)):
        # Keep None in place so positional lists like [x, y, z] stay aligned.
        return [_json_safe(x) for x in v]
    return str(v)


def _clean_extra(row, skip: set) -> dict:
    """Build the JSONB extra dict from a flattened events row, minus `skip` columns."""
    result = {}
    for k, v in row.items():
        if k in skip:
            continue
        cleaned = _json_safe(v)
        if cleaned is not None:
            result[k] = cleaned
    return result


# ─────────────────────────────────────────────────────────────────
# Loaders
# ─────────────────────────────────────────────────────────────────


def load_competition(conn: psycopg.Connection, competition_id: int, season_id: int):
    comps = sb.competitions()
    mask = (comps["competition_id"] == competition_id) & (comps["season_id"] == season_id)
    row = comps[mask]
    if row.empty:
        raise ValueError(
            f"Competition {competition_id}/{season_id} not found in StatsBomb open data."
        )
    r = row.iloc[0]
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO competitions
                (competition_id, competition_name, country_name, competition_gender, is_international)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (competition_id) DO UPDATE SET
                competition_name   = EXCLUDED.competition_name,
                country_name       = EXCLUDED.country_name,
                competition_gender = EXCLUDED.competition_gender,
                is_international   = EXCLUDED.is_international
            """,
            (
                int(r["competition_id"]), r["competition_name"], r["country_name"],
                r["competition_gender"], bool(r["competition_international"]),
            ),
        )
        cur.execute(
            """
            INSERT INTO seasons (season_id, season_name)
            VALUES (%s, %s)
            ON CONFLICT (season_id) DO NOTHING
            """,
            (int(r["season_id"]), r["season_name"]),
        )
        cur.execute(
            """
            INSERT INTO competition_seasons (competition_id, season_id)
            VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            (int(r["competition_id"]), int(r["season_id"])),
        )
    conn.commit()
    return r


def load_matches(conn: psycopg.Connection, competition_id: int, season_id: int) -> list[dict]:
    """
    statsbombpy flattens match JSON so that:
      m["home_team"]    → team name string   (e.g. "England")
      m["home_team_id"] → integer ID
      m["away_team"]    → team name string
      m["away_team_id"] → integer ID
      m["competition_stage"] → stage name string (may be absent)
    """
    matches_df = sb.matches(competition_id=competition_id, season_id=season_id)
    loaded = []
    with conn.cursor() as cur:
        for _, m in matches_df.iterrows():
            home_team_id = int(m["home_team_id"])
            away_team_id = int(m["away_team_id"])
            home_team_name = str(m["home_team"])
            away_team_name = str(m["away_team"])

            cur.execute(
                "INSERT INTO teams (team_id, team_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (home_team_id, home_team_name),
            )
            cur.execute(
                "INSERT INTO teams (team_id, team_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (away_team_id, away_team_name),
            )

            stage = _nan_to_none(m.get("competition_stage")) or ""

            cur.execute(
                """
                INSERT INTO matches
                    (match_id, competition_id, season_id, match_date,
                     home_team_id, away_team_id, home_score, away_score, stage)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (match_id) DO NOTHING
                """,
                (
                    int(m["match_id"]),
                    competition_id,
                    season_id,
                    str(m["match_date"]),
                    home_team_id,
                    away_team_id,
                    int(_nan_to_none(m.get("home_score")) or 0),
                    int(_nan_to_none(m.get("away_score")) or 0),
                    str(stage),
                ),
            )
            loaded.append({"match_id": int(m["match_id"])})
    conn.commit()
    return loaded


def load_events_for_match(conn: psycopg.Connection, match_id: int):
    """
    statsbombpy flattens event JSON so that player_id, player_name,
    team_id, team_name, and type are direct scalar columns — not nested dicts.
    location is a Python list [x, y] when present, or NaN when absent.
    """
    events_df = sb.events(match_id=match_id)

    skip = {
        "id", "index", "period", "timestamp", "minute", "second",
        "type", "player_id", "player", "team_id", "team",
        "location", "match_id",
    }

    with conn.cursor() as cur:
        for _, e in events_df.iterrows():
            player_id = _nan_to_none(e.get("player_id"))
            # statsbombpy puts the display name in the "player" column
            player_name = _nan_to_none(e.get("player")) or ""
            team_id = _nan_to_none(e.get("team_id"))
            event_type = str(_nan_to_none(e.get("type")) or "")

            if player_id is not None:
                player_id = int(player_id)
                cur.execute(
                    """
                    INSERT INTO players (player_id, player_name) VALUES (%s, %s)
                    ON CONFLICT (player_id) DO UPDATE
                        SET player_name = EXCLUDED.player_name
                        WHERE players.player_name = ''
                    """,
                    (player_id, player_name),
                )

            if team_id is not None:
                team_id = int(team_id)

            # location is a list [x, y] or NaN
            raw_loc = e.get("location")
            if isinstance(raw_loc, (list, tuple)) and len(raw_loc) >= 2:
                loc_x, loc_y = raw_loc[0], raw_loc[1]
            else:
                loc_x, loc_y = None, None

            extra = _clean_extra(e, skip)

            cur.execute(
                """
                INSERT INTO events
                    (event_id, match_id, index, period, timestamp,
                     minute, second, type, player_id, team_id,
                     location_x, location_y, extra)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (event_id) DO UPDATE SET
                    index      = EXCLUDED.index,
                    period     = EXCLUDED.period,
                    timestamp  = EXCLUDED.timestamp,
                    minute     = EXCLUDED.minute,
                    second     = EXCLUDED.second,
                    type       = EXCLUDED.type,
                    player_id  = EXCLUDED.player_id,
                    team_id    = EXCLUDED.team_id,
                    location_x = EXCLUDED.location_x,
                    location_y = EXCLUDED.location_y,
                    extra      = EXCLUDED.extra
                """,
                (
                    str(e["id"]),
                    match_id,
                    int(e.get("index", 0)),
                    int(e.get("period", 0)),
                    str(e.get("timestamp", "00:00:00.000")),
                    int(e.get("minute", 0)),
                    int(e.get("second", 0)),
                    event_type,
                    player_id,
                    team_id,
                    loc_x,
                    loc_y,
                    psycopg.types.json.Jsonb(extra),
                ),
            )
    conn.commit()


def load_player_nicknames(conn: psycopg.Connection, match_id: int):
    """Store StatsBomb's football names (e.g. Pedri) alongside canonical player names.

    Lineups include unused substitutes too; update existing players only, so this
    does not create appearances or change the population of the statistics tables.
    """
    rows = []
    for lineup in sb.lineups(match_id=match_id).values():
        for _, player in lineup.iterrows():
            nickname = _nan_to_none(player.get("player_nickname"))
            player_id = _nan_to_none(player.get("player_id"))
            if isinstance(nickname, str) and nickname.strip() and player_id is not None:
                rows.append((nickname.strip(), int(player_id), nickname.strip()))
    with conn.cursor() as cur:
        cur.executemany(
            "UPDATE players SET nickname = %s WHERE player_id = %s AND nickname IS DISTINCT FROM %s",
            rows,
        )
    conn.commit()


def _upsert_minutes(cur, competition_id: int, season_id: int):
    """
    Create a player_match_stats row for every appearance (from lineups and
    substitutions, so players with no on-ball events are included) and set
    minutes_played using the elapsed-time model in minutes.py.
    """
    scope = """
        FROM events e
        JOIN matches m ON m.match_id = e.match_id
        WHERE m.competition_id = %(comp)s AND m.season_id = %(season)s
    """
    params = {"comp": competition_id, "season": season_id}

    cur.execute(
        f"""
        SELECT e.match_id, e.period, MAX(EXTRACT(EPOCH FROM e.timestamp))::float
        {scope}
        GROUP BY e.match_id, e.period
        """,
        params,
    )
    period_lengths: dict[int, dict[int, float]] = defaultdict(dict)
    for match_id, period, length in cur.fetchall():
        period_lengths[match_id][period] = length

    cur.execute(
        f"""
        SELECT e.match_id, e.period, EXTRACT(EPOCH FROM e.timestamp)::float,
               e.type, e.player_id, e.team_id, e.extra
        {scope}
          AND (e.type IN ('Starting XI', 'Substitution', 'Player Off', 'Player On')
               OR e.extra ? 'foul_committed_card'
               OR e.extra ? 'bad_behaviour_card')
        ORDER BY e.match_id, e.index
        """,
        params,
    )
    events_by_match: dict[int, list[dict]] = defaultdict(list)
    for match_id, period, t, type_, player_id, team_id, extra in cur.fetchall():
        events_by_match[match_id].append({
            "period": period, "t": t, "type": type_,
            "player_id": player_id, "team_id": team_id, "extra": extra,
        })

    players, rows = [], []
    for match_id, events in events_by_match.items():
        for app in compute_appearances(events, period_lengths[match_id]):
            players.append((app.player_id, app.player_name))
            rows.append((app.player_id, match_id, app.team_id, round(seconds_played(app) / 60, 2)))

    cur.executemany(
        """
        INSERT INTO players (player_id, player_name) VALUES (%s, %s)
        ON CONFLICT (player_id) DO UPDATE
            SET player_name = EXCLUDED.player_name
            WHERE players.player_name = ''
        """,
        players,
    )
    cur.executemany(
        """
        INSERT INTO player_match_stats (player_id, match_id, team_id, minutes_played)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (player_id, match_id) DO UPDATE
            SET minutes_played = EXCLUDED.minutes_played
        """,
        rows,
    )


def aggregate_player_stats(conn: psycopg.Connection, competition_id: int, season_id: int):
    """
    Aggregate raw events → player_match_stats → player_tournament_stats.

    StatsBomb field names used here (flattened format):
      - shot_outcome      : "Goal", "Saved", "Off T", etc.
      - shot_statsbomb_xg : float
      - pass_outcome      : NULL means completed, any value means not completed
      - dribble_outcome   : "Complete" or "Incomplete"
      - duel_type         : "Tackle" (tackles are Duel events, not a separate type)
      - period 5          : penalty shootout — excluded from shot/xG counts
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO player_match_stats
                (player_id, match_id, team_id,
                 shots, shots_on_target, goals, xg,
                 passes_attempted, passes_completed, key_passes,
                 dribbles_attempted, dribbles_completed,
                 pressures, tackles, interceptions,
                 progressive_passes, progressive_carries)
            SELECT
                e.player_id,
                e.match_id,
                e.team_id,

                -- Shots: exclude period 5 (penalty shootout)
                COUNT(*) FILTER (
                    WHERE e.type = 'Shot' AND e.period != 5
                ) AS shots,

                -- Shots on target: Goal or Saved, excluding shootout
                COUNT(*) FILTER (
                    WHERE e.type = 'Shot'
                      AND e.period != 5
                      AND e.extra->>'shot_outcome' IN ('Goal', 'Saved')
                ) AS shots_on_target,

                -- Goals: exclude shootout penalties
                COUNT(*) FILTER (
                    WHERE e.type = 'Shot'
                      AND e.period != 5
                      AND e.extra->>'shot_outcome' = 'Goal'
                ) AS goals,

                -- xG: exclude shootout
                COALESCE(
                    SUM((e.extra->>'shot_statsbomb_xg')::numeric)
                    FILTER (WHERE e.type = 'Shot' AND e.period != 5),
                    0
                ) AS xg,

                COUNT(*) FILTER (WHERE e.type = 'Pass') AS passes_attempted,

                -- Completed passes: pass_outcome is NULL when completed
                COUNT(*) FILTER (
                    WHERE e.type = 'Pass'
                      AND (e.extra->>'pass_outcome') IS NULL
                ) AS passes_completed,

                -- Key passes lead directly to a shot. StatsBomb flags passes before a goal
                -- as goal assists and passes before other shots as shot assists, never both.
                COUNT(*) FILTER (
                    WHERE e.type = 'Pass'
                      AND (e.extra->>'pass_shot_assist' = 'true'
                           OR e.extra->>'pass_goal_assist' = 'true')
                ) AS key_passes,

                COUNT(*) FILTER (WHERE e.type = 'Dribble') AS dribbles_attempted,

                COUNT(*) FILTER (
                    WHERE e.type = 'Dribble'
                      AND e.extra->>'dribble_outcome' = 'Complete'
                ) AS dribbles_completed,

                COUNT(*) FILTER (WHERE e.type = 'Pressure') AS pressures,

                -- Tackles are Duel events with duel_type = 'Tackle'
                COUNT(*) FILTER (
                    WHERE e.type = 'Duel'
                      AND e.extra->>'duel_type' = 'Tackle'
                ) AS tackles,

                COUNT(*) FILTER (WHERE e.type = 'Interception') AS interceptions,

                -- is_progressive() is defined in db/schema.sql. Set pieces are excluded.
                COUNT(*) FILTER (
                    WHERE e.type = 'Pass'
                      AND e.extra->>'pass_outcome' IS NULL
                      AND COALESCE(e.extra->>'pass_type', '')
                          NOT IN ('Corner', 'Free Kick', 'Goal Kick', 'Kick Off', 'Throw-in')
                      AND is_progressive(e.location_x, e.location_y,
                                         (e.extra->'pass_end_location'->>0)::numeric,
                                         (e.extra->'pass_end_location'->>1)::numeric)
                ) AS progressive_passes,

                COUNT(*) FILTER (
                    WHERE e.type = 'Carry'
                      AND is_progressive(e.location_x, e.location_y,
                                         (e.extra->'carry_end_location'->>0)::numeric,
                                         (e.extra->'carry_end_location'->>1)::numeric)
                ) AS progressive_carries

            FROM events e
            JOIN matches m ON m.match_id = e.match_id
            WHERE m.competition_id = %s
              AND m.season_id = %s
              AND e.player_id IS NOT NULL
            GROUP BY e.player_id, e.match_id, e.team_id
            ON CONFLICT (player_id, match_id) DO UPDATE SET
                shots              = EXCLUDED.shots,
                shots_on_target    = EXCLUDED.shots_on_target,
                goals              = EXCLUDED.goals,
                xg                 = EXCLUDED.xg,
                passes_attempted   = EXCLUDED.passes_attempted,
                passes_completed   = EXCLUDED.passes_completed,
                key_passes         = EXCLUDED.key_passes,
                dribbles_attempted = EXCLUDED.dribbles_attempted,
                dribbles_completed = EXCLUDED.dribbles_completed,
                pressures          = EXCLUDED.pressures,
                tackles            = EXCLUDED.tackles,
                interceptions      = EXCLUDED.interceptions,
                progressive_passes  = EXCLUDED.progressive_passes,
                progressive_carries = EXCLUDED.progressive_carries
            """,
            (competition_id, season_id),
        )

        _upsert_minutes(cur, competition_id, season_id)

        # player_tournament_stats has one row per player per tournament; a player with two
        # teams (possible in club seasons) would otherwise fail as a primary-key conflict.
        cur.execute(
            """
            SELECT pms.player_id, array_agg(DISTINCT pms.team_id)
            FROM player_match_stats pms
            JOIN matches m ON m.match_id = pms.match_id
            WHERE m.competition_id = %s AND m.season_id = %s
            GROUP BY pms.player_id
            HAVING COUNT(DISTINCT pms.team_id) > 1
            LIMIT 5
            """,
            (competition_id, season_id),
        )
        multi_team = cur.fetchall()
        if multi_team:
            raise ValueError(
                f"Players with more than one team in {competition_id}/{season_id} "
                f"(player_id, team_ids): {multi_team}. Tournament totals assume one team per player."
            )

        cur.execute(
            """
            INSERT INTO player_tournament_stats
                (player_id, competition_id, season_id, team_id,
                 matches_played, minutes_played, shots, shots_on_target, goals, xg,
                 passes_attempted, passes_completed, key_passes,
                 dribbles_attempted, dribbles_completed,
                 pressures, tackles, interceptions,
                 progressive_passes, progressive_carries)
            SELECT
                pms.player_id,
                m.competition_id,
                m.season_id,
                pms.team_id,
                -- A bench booking creates a 0-minute row for a player who never came on.
                COUNT(DISTINCT pms.match_id) FILTER (WHERE pms.minutes_played > 0) AS matches_played,
                SUM(pms.minutes_played)          AS minutes_played,
                SUM(pms.shots)                   AS shots,
                SUM(pms.shots_on_target)         AS shots_on_target,
                SUM(pms.goals)                   AS goals,
                SUM(pms.xg)                      AS xg,
                SUM(pms.passes_attempted)        AS passes_attempted,
                SUM(pms.passes_completed)        AS passes_completed,
                SUM(pms.key_passes)              AS key_passes,
                SUM(pms.dribbles_attempted)      AS dribbles_attempted,
                SUM(pms.dribbles_completed)      AS dribbles_completed,
                SUM(pms.pressures)               AS pressures,
                SUM(pms.tackles)                 AS tackles,
                SUM(pms.interceptions)           AS interceptions,
                SUM(pms.progressive_passes)      AS progressive_passes,
                SUM(pms.progressive_carries)     AS progressive_carries
            FROM player_match_stats pms
            JOIN matches m ON m.match_id = pms.match_id
            WHERE m.competition_id = %s AND m.season_id = %s
            GROUP BY pms.player_id, m.competition_id, m.season_id, pms.team_id
            ON CONFLICT (player_id, competition_id, season_id) DO UPDATE SET
                matches_played     = EXCLUDED.matches_played,
                minutes_played     = EXCLUDED.minutes_played,
                shots              = EXCLUDED.shots,
                shots_on_target    = EXCLUDED.shots_on_target,
                goals              = EXCLUDED.goals,
                xg                 = EXCLUDED.xg,
                passes_attempted   = EXCLUDED.passes_attempted,
                passes_completed   = EXCLUDED.passes_completed,
                key_passes         = EXCLUDED.key_passes,
                dribbles_attempted = EXCLUDED.dribbles_attempted,
                dribbles_completed = EXCLUDED.dribbles_completed,
                pressures          = EXCLUDED.pressures,
                tackles            = EXCLUDED.tackles,
                interceptions      = EXCLUDED.interceptions,
                progressive_passes  = EXCLUDED.progressive_passes,
                progressive_carries = EXCLUDED.progressive_carries
            """,
            (competition_id, season_id),
        )

        # Primary position = the position recorded on most of the player's events.
        cur.execute(
            """
            WITH pos AS (
                SELECT DISTINCT ON (e.player_id)
                       e.player_id, e.extra->>'position' AS position
                FROM events e
                JOIN matches m ON m.match_id = e.match_id
                WHERE m.competition_id = %(comp)s AND m.season_id = %(season)s
                  AND e.player_id IS NOT NULL
                  AND e.extra ? 'position'
                GROUP BY e.player_id, e.extra->>'position'
                ORDER BY e.player_id, COUNT(*) DESC, e.extra->>'position'
            )
            UPDATE player_tournament_stats s
            SET primary_position = pos.position,
                position_group = CASE
                    WHEN pos.position = 'Goalkeeper' THEN 'Goalkeeper'
                    WHEN pos.position IN ('Center Back', 'Left Center Back', 'Right Center Back')
                        THEN 'Centre-back'
                    WHEN pos.position IN ('Left Back', 'Right Back', 'Left Wing Back', 'Right Wing Back')
                        THEN 'Full-back'
                    WHEN pos.position LIKE '%%Defensive Midfield' THEN 'Defensive midfielder'
                    WHEN pos.position IN ('Center Midfield', 'Left Center Midfield', 'Right Center Midfield')
                        THEN 'Central midfielder'
                    WHEN pos.position LIKE '%%Attacking Midfield' THEN 'Attacking midfielder'
                    WHEN pos.position IN ('Left Wing', 'Right Wing', 'Left Midfield', 'Right Midfield')
                        THEN 'Winger'
                    WHEN pos.position IN ('Center Forward', 'Left Center Forward',
                                          'Right Center Forward', 'Secondary Striker')
                        THEN 'Striker'
                END
            FROM pos
            WHERE s.player_id = pos.player_id
              AND s.competition_id = %(comp)s AND s.season_id = %(season)s
            """,
            {"comp": competition_id, "season": season_id},
        )
    conn.commit()


# ─────────────────────────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────────────────────────


def run_ingest(
    competition_id: int,
    season_id: int,
    embed: bool = True,
    max_matches: int | None = None,
    reaggregate: bool = False,
) -> dict:
    """Loads one tournament. With reaggregate, events already in the database are reused
    (no event download), e.g. after a stat definition changes. Metadata and minutes are refreshed."""
    print("Connecting to database…")
    conn = get_conn()
    status_started = False
    try:
        print("Loading competition metadata…")
        load_competition(conn, competition_id, season_id)

        print("Loading matches…")
        matches = load_matches(conn, competition_id, season_id)
        expected = len(matches)
        print(f"  {expected} matches found.")
        _set_load_status(conn, competition_id, season_id, "loading", expected)
        status_started = True
        if max_matches is not None:
            matches = matches[:max_matches]
            print(f"  Limiting event load to {len(matches)} match(es).")

        if reaggregate:
            print("Reusing events already in the database.")
        else:
            print("Loading events (this takes a few minutes)…")
            for m in tqdm(matches):
                load_events_for_match(conn, m["match_id"])

        print("Aggregating player stats…")
        aggregate_player_stats(conn, competition_id, season_id)

        print("Loading player nicknames from lineups…")
        for m in tqdm(matches):
            load_player_nicknames(conn, m["match_id"])

        if embed:
            from embeddings import generate_profiles_and_embed
            print("Generating embeddings…")
            generate_profiles_and_embed(conn, competition_id, season_id)

        loaded = _count_loaded_matches(conn, competition_id, season_id)
        status = "ready" if embed and max_matches is None and loaded == expected else "partial"
        _set_load_status(conn, competition_id, season_id, status, expected, loaded)
        print(f"Status: {status} ({loaded}/{expected} matches with events).")
        return {
            "competition_id": competition_id,
            "season_id": season_id,
            "matches_loaded": loaded,
            "matches_expected": expected,
            "status": status,
        }
    except BaseException:
        conn.rollback()
        if status_started:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE tournament_loads SET status = 'failed', updated_at = NOW() "
                    "WHERE competition_id = %s AND season_id = %s",
                    (competition_id, season_id),
                )
            conn.commit()
        raise
    finally:
        conn.close()


def _count_loaded_matches(conn: psycopg.Connection, competition_id: int, season_id: int) -> int:
    """Matches that actually have events, not just match metadata."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) FROM matches m
            WHERE m.competition_id = %s AND m.season_id = %s
              AND EXISTS (SELECT 1 FROM events e WHERE e.match_id = m.match_id)
            """,
            (competition_id, season_id),
        )
        return cur.fetchone()[0]


def _set_load_status(conn, competition_id, season_id, status, expected, loaded=0):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tournament_loads
                (competition_id, season_id, matches_expected, matches_loaded, status)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (competition_id, season_id) DO UPDATE SET
                matches_expected = EXCLUDED.matches_expected,
                matches_loaded   = EXCLUDED.matches_loaded,
                status           = EXCLUDED.status,
                updated_at       = NOW()
            """,
            (competition_id, season_id, expected, loaded, status),
        )
    conn.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--competition_id", type=int)
    target.add_argument("--all", action="store_true",
                        help="load every tournament in TOURNAMENTS (optionally filtered by --gender)")
    parser.add_argument("--season_id", type=int)
    parser.add_argument("--gender", choices=["male", "female"])
    parser.add_argument("--no-embed", action="store_true")
    parser.add_argument("--max-matches", type=int, default=None)
    parser.add_argument("--reaggregate", action="store_true",
                        help="rebuild stats and profiles from events already loaded, without downloading them")
    args = parser.parse_args()

    if args.all:
        targets = [(c, s) for c, s, g, _ in TOURNAMENTS if args.gender in (None, g)]
    elif args.season_id is None:
        parser.error("--season_id is required with --competition_id")
    else:
        targets = [(args.competition_id, args.season_id)]

    for competition_id, season_id in targets:
        print(f"\n=== {competition_id}/{season_id} ===")
        run_ingest(competition_id, season_id, embed=not args.no_embed, max_matches=args.max_matches,
                   reaggregate=args.reaggregate)
