"""Compare the derived snapshot with the independent raw-JSON oracle, without an LLM."""
import os
import unicodedata

import psycopg
from psycopg.sql import SQL, Identifier, Literal
import pytest
from run import load_truth

URL = os.environ.get("SCOUTGPT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Set SCOUTGPT_TEST_DATABASE_URL to verify the snapshot oracle.")
TRUTH = load_truth()
FACTS = [(f"{case}-{i}", fact) for case, facts in TRUTH.items() for i, fact in enumerate(facts)]


@pytest.fixture(scope="module")
def db():
    with psycopg.connect(URL, options="-c default_transaction_read_only=on") as conn:
        yield conn


def folded(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


@pytest.mark.parametrize("case_id,fact", FACTS, ids=[key for key, _ in FACTS])
def test_snapshot_matches_independent_truth(db, case_id, fact):
    spec = fact["spec"]
    c, s = map(int, spec["tournament"].split(":"))
    with db.transaction(), db.cursor() as cur:
        cur.execute(SQL("SET LOCAL scoutgpt.scope = {}").format(Literal(spec["tournament"])))
        kind, names = spec["type"], []
        if kind in ("PlayerStat", "PlayerMatches", "Leader"):
            stat = spec.get("stat", "matches_played")
            assert stat in {"goals", "shots", "xg", "passes_attempted", "passes_completed", "key_passes", "matches_played"}
            cur.execute(SQL("""
                SELECT p.player_name, s.{} FROM player_tournament_stats s JOIN players p USING (player_id)
                WHERE s.competition_id = %s AND s.season_id = %s
            """).format(Identifier(stat)), (c, s))
            rows = cur.fetchall()
            if kind == "Leader":
                value = max(value for _, value in rows)
                names = sorted(folded(name) for name, n in rows if n == value)
            else:
                hits = [value for name, value in rows if folded(name) == folded(spec["player"])]
                assert len(hits) == 1, (case_id, spec["player"], hits)
                value = hits[0]
            numbers = [round(float(value), 2) if stat == "xg" else int(value)]
        else:
            cur.execute("""
                SELECT h.team_name, a.team_name, m.home_score, m.away_score
                FROM matches m JOIN teams h ON h.team_id = m.home_team_id
                JOIN teams a ON a.team_id = m.away_team_id
                WHERE m.competition_id = %s AND m.season_id = %s
            """, (c, s))
            games = cur.fetchall()
            if kind == "TournamentGoals":
                numbers = [sum(hg + ag for _, _, hg, ag in games)]
            else:
                team_games = [(hg, ag, away) if home == spec["team"] else (ag, hg, home)
                              for home, away, hg, ag in games if spec["team"] in (home, away)]
                assert team_games, (case_id, spec["team"])
                if kind == "TeamMatches":
                    numbers = [len(team_games)]
                elif kind == "TeamGoals":
                    numbers = [sum(g[1 if spec.get("conceded") else 0] for g in team_games)]
                else:
                    assert kind == "MatchScore"
                    final = [g for g in team_games if g[2] == spec["opponent"]]
                    assert len(final) == 1
                    numbers = list(final[0][:2])
        assert numbers == fact["numbers"], (case_id, numbers, fact["says"])
        assert names == sorted(folded(n) for n in fact["names"]), (case_id, names, fact["names"])
