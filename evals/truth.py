"""
Computes the expected answers for evals/cases.py straight from StatsBomb's raw open-data JSON.

Deliberately independent of the app: no database, no statsbombpy, nothing from ingest/.
If the pipeline mis-parses or mis-defines a stat, the evals disagree with it instead of
confirming it. Standard library only.

  python evals/truth.py        # writes evals/ground_truth.json (commit it)

Raw files are cached gzipped in evals/.cache (about 150 MB for all ten tournaments).
"""

import difflib
import gzip
import hashlib
import json
import sys
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from cases import (CASES, LABELS, Leader, MatchScore, PlayerMatches, PlayerStat, TeamGoals, TeamMatches,
                   TournamentGoals)

SOURCE_REVISION = "4b73468fc5b0f1950f9f66fada70ad3a4f9327cb"
RAW = f"https://raw.githubusercontent.com/statsbomb/open-data/{SOURCE_REVISION}/data"
HERE = Path(__file__).parent
CACHE = HERE / ".cache" / SOURCE_REVISION
OUT = HERE / "ground_truth.json"
META = HERE / "ground_truth.meta.json"


def content_hash(path: Path) -> str:
    """Normalize checkout line endings, so Windows and Linux verify the same content."""
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def fetch(path: str):
    cached = CACHE / f"{path}.gz"
    if not cached.exists():
        cached.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{RAW}/{path}", timeout=60) as response:
            body = response.read()
        tmp = cached.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(body))
        tmp.replace(cached)
    return json.loads(gzip.decompress(cached.read_bytes()))


class Tournament:
    """Per-player totals and match results for one tournament, from raw events and matches."""

    def __init__(self, key: str):
        competition, season = key.split(":")
        self.key = key
        self.matches = fetch(f"matches/{competition}/{season}.json")
        with ThreadPoolExecutor(8) as pool:
            events = pool.map(lambda m: fetch(f"events/{m['match_id']}.json"), self.matches)
            self.players = defaultdict(lambda: defaultdict(float))
            for match_events in events:
                for e in match_events:
                    self._count(e)

    def _count(self, e: dict):
        if "player" not in e:
            return
        p = self.players[e["player"]["name"]]
        kind = e["type"]["name"]
        if kind == "Shot" and e["period"] != 5:  # period 5 is the penalty shootout
            p["shots"] += 1
            p["xg"] += e["shot"].get("statsbomb_xg", 0)
            p["goals"] += e["shot"]["outcome"]["name"] == "Goal"
        elif kind == "Pass":
            p["passes_attempted"] += 1
            p["passes_completed"] += "outcome" not in e["pass"]
            # "Passes leading directly to a shot": StatsBomb flags assists to goals and to
            # other shots separately (goal_assist / shot_assist), never both.
            p["key_passes"] += bool(e["pass"].get("shot_assist") or e["pass"].get("goal_assist"))

    def player_matches(self, name: str) -> int:
        """Matches in which the player was on the pitch: lineups list positions only from then on."""
        self.player(name)  # fails clearly on an unknown name
        with ThreadPoolExecutor(8) as pool:
            lineups = pool.map(lambda m: fetch(f"lineups/{m['match_id']}.json"), self.matches)
            return sum(any(p["player_name"] == name and p["positions"] for team in teams for p in team["lineup"])
                       for teams in lineups)

    def player(self, name: str) -> dict:
        if name not in self.players:
            close = difflib.get_close_matches(name, self.players, n=5, cutoff=0.4)
            raise SystemExit(f"{name!r} not found in {LABELS[self.key]}. Close: {close}")
        return self.players[name]

    def team_matches(self, team: str) -> list[tuple[int, int, str]]:
        """(goals for, goals against, opponent) per match, excluding shootouts."""
        games = []
        for m in self.matches:
            home, away = m["home_team"]["home_team_name"], m["away_team"]["away_team_name"]
            if team == home:
                games.append((m["home_score"], m["away_score"], away))
            elif team == away:
                games.append((m["away_score"], m["home_score"], home))
        if not games:
            teams = {m["home_team"]["home_team_name"] for m in self.matches}
            raise SystemExit(f"{team!r} not found in {LABELS[self.key]}. Close: {difflib.get_close_matches(team, teams)}")
        return games


def resolve(fact, tournaments: dict[str, Tournament]) -> dict:
    t = tournaments[fact.tournament]
    label = LABELS[fact.tournament]
    if isinstance(fact, PlayerStat):
        # The question names the player, so only the number is required in the answer.
        value = rounded(fact.stat, t.player(fact.player)[fact.stat])
        return {"numbers": [value], "names": [], "says": f"{fact.player} {fact.stat} at {label} = {value}"}
    if isinstance(fact, PlayerMatches):
        value = t.player_matches(fact.player)
        return {"numbers": [value], "names": [], "says": f"{fact.player} played {value} matches at {label}"}
    if isinstance(fact, Leader):
        best = max(p[fact.stat] for p in t.players.values())
        names = sorted(n for n, p in t.players.items() if p[fact.stat] == best)
        value = rounded(fact.stat, best)
        return {"numbers": [value], "names": names, "says": f"most {fact.stat} at {label}: {value} by {', '.join(names)}"}
    if isinstance(fact, TeamGoals):
        games = t.team_matches(fact.team)
        value = sum(against if fact.conceded else scored for scored, against, _ in games)
        what = "conceded" if fact.conceded else "scored"
        return {"numbers": [value], "names": [], "says": f"{fact.team} {what} {value} at {label}"}
    if isinstance(fact, TeamMatches):
        value = len(t.team_matches(fact.team))
        return {"numbers": [value], "names": [], "says": f"{fact.team} played {value} matches at {label}"}
    if isinstance(fact, MatchScore):
        games = [g for g in t.team_matches(fact.team) if g[2] == fact.opponent]
        if len(games) != 1:
            raise SystemExit(f"Expected one {fact.team} v {fact.opponent} match at {label}, found {len(games)}")
        scored, against, _ = games[0]
        return {"numbers": [scored, against], "names": [], "says": f"{fact.team} {scored}-{against} {fact.opponent} at {label}"}
    if isinstance(fact, TournamentGoals):
        value = sum(m["home_score"] + m["away_score"] for m in t.matches)
        return {"numbers": [value], "names": [], "says": f"{value} goals at {label}"}
    raise TypeError(f"Unknown fact {fact!r}")


def rounded(stat: str, value: float):
    return round(value, 2) if stat == "xg" else int(value)


def spec(fact) -> dict:
    return {"type": type(fact).__name__, **asdict(fact)}


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # player names on a Windows console
    needed = sorted({f.tournament for case in CASES for f in case.facts})
    tournaments = {}
    for key in needed:
        print(f"Loading {LABELS[key]}…", flush=True)
        tournaments[key] = Tournament(key)

    truth = {}
    for case in CASES:
        if case.facts:
            facts = [{"spec": spec(f), **resolve(f, tournaments)} for f in case.facts]
            truth[case.id] = facts
            for f in facts:
                print(f"  {case.id}: {f['says']}")
    OUT.write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    META.write_text(json.dumps({
        "source_revision": SOURCE_REVISION,
        "source_url": RAW,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generator_sha256": content_hash(Path(__file__)),
        "truth_sha256": content_hash(OUT),
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(truth)} cases to {OUT.relative_to(HERE.parent)}")


if __name__ == "__main__":
    sys.exit(main())
