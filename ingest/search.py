"""
Try the player similarity search from the command line.

  python search.py "ball-playing centre-back"
  python search.py "presses opponents intensely" --position Striker --position Winger
  python search.py --like "Toni Kroos"
"""

import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from embeddings import ROLE_NAMES, embed_texts

MAX_RESULTS = 50
DEFAULT_COMPETITION = 43
DEFAULT_SEASON = 3


def get_conn(scope: str):
    """
    Search uses the read-only URL, independently of the ingest credentials. Row-level
    security shows that role only the tournament(s) in `scope` ('<competition>:<season>').
    """
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    url = os.environ.get("READONLY_DATABASE_URL") or (
        "postgresql://scout_readonly:readonly@localhost:5432/scoutgpt"
    )
    return psycopg.connect(
        url, connect_timeout=10,
        options=f"-c default_transaction_read_only=on -c statement_timeout=5000 -c scoutgpt.scope={scope}",
    )


def normalize_position(value: str) -> str:
    names = {name.casefold(): name for name in ROLE_NAMES}
    try:
        return names[value.strip().casefold()]
    except KeyError:
        raise ValueError(f"Unknown position '{value}'. Choose from: {', '.join(ROLE_NAMES)}.") from None

RESULT_SQL = """
    SELECT p.player_name, t.team_name, s.position_group,
           ROUND(s.minutes_played) AS minutes,
           1 - (pp.embedding <=> %(vec)s::vector) AS similarity
    FROM player_profiles pp
    JOIN players p ON p.player_id = pp.player_id
    JOIN player_tournament_stats s
      ON s.player_id = pp.player_id
     AND s.competition_id = pp.competition_id AND s.season_id = pp.season_id
    JOIN teams t ON t.team_id = s.team_id
    WHERE pp.competition_id = %(competition)s AND pp.season_id = %(season)s
      AND pp.player_id <> %(exclude)s
      AND (%(positions)s::text[] IS NULL OR s.position_group = ANY(%(positions)s::text[]))
    ORDER BY pp.embedding <=> %(vec)s::vector, pp.player_id
    LIMIT %(k)s
"""

LIKE_SQL = """
    SELECT pp.player_id, p.player_name, pp.embedding::text
    FROM player_profiles pp JOIN players p USING (player_id)
    WHERE pp.competition_id = %(competition)s AND pp.season_id = %(season)s
      AND p.player_name ILIKE %(pattern)s
    ORDER BY (lower(p.player_name) = lower(%(name)s)) DESC, p.player_name, pp.player_id
    LIMIT 11
"""


def search(
    query: str | None, like: str | None, k: int,
    positions: list[str] | None = None,
    competition_id: int = DEFAULT_COMPETITION, season_id: int = DEFAULT_SEASON,
):
    query = query.strip() if query else None
    like = like.strip() if like else None
    if bool(query) == bool(like):
        raise ValueError("Give either a nonempty style query or --like, but not both.")
    if not 1 <= k <= MAX_RESULTS:
        raise ValueError(f"Result count must be between 1 and {MAX_RESULTS}.")
    if competition_id <= 0 or season_id <= 0:
        raise ValueError("Competition and season IDs must be positive.")
    positions = list(dict.fromkeys(normalize_position(p) for p in positions)) if positions else None
    params = {"competition": competition_id, "season": season_id}
    with get_conn(f"{competition_id}:{season_id}") as conn, conn.cursor() as cur:
        exclude = -1
        if like:
            # Treat the input as a literal name fragment, not a SQL LIKE pattern.
            escaped = like.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            cur.execute(LIKE_SQL, {**params, "name": like, "pattern": f"%{escaped}%"})
            found = cur.fetchall()
            if not found:
                raise ValueError(
                    f"No profiled player matches '{like}' in competition {competition_id}, season {season_id}."
                )
            exact = [row for row in found if row[1].casefold() == like.casefold()]
            matches = exact or found
            if len(matches) != 1:
                names = ", ".join(row[1] for row in matches[:10])
                raise ValueError(f"Ambiguous player name '{like}': {names}. Use a more specific full name.")
            exclude, _, vec = matches[0]
        else:
            vec = str(embed_texts([query])[0])

        cur.execute(RESULT_SQL, {
            **params, "vec": vec, "exclude": exclude, "k": k, "positions": positions,
        })
        return cur.fetchall()


def main(argv=None):
    # Preserve names such as Modric's when output is redirected on Windows.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("query", nargs="?")
    parser.add_argument("--like", help="find players similar to this player")
    parser.add_argument("-k", type=int, default=5)
    parser.add_argument("--position", action="append",
                        help="restrict to a position group, e.g. Striker (repeatable)")
    parser.add_argument("--competition-id", "--competition_id", type=int,
                        default=DEFAULT_COMPETITION, help="competition ID (default: 43, World Cup)")
    parser.add_argument("--season-id", "--season_id", type=int,
                        default=DEFAULT_SEASON, help="season ID (default: 3, 2018)")
    args = parser.parse_args(argv)
    try:
        rows = search(args.query, args.like, args.k, args.position, args.competition_id, args.season_id)
    except (ValueError, RuntimeError, psycopg.Error) as exc:
        parser.exit(2, f"error: {exc}\n")
    for name, team, group, minutes, sim in rows:
        print(f"  {sim:.3f}  {name} ({team}, {group}, {minutes} min)")
    if not rows:
        print("No profiles matched this tournament and position filter.")


if __name__ == "__main__":
    main()
