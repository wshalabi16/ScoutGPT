"""
Runs the eval cases against a running ScoutGPT server and scores them.

  python evals/run.py                              # every case, against http://localhost:3000
  python evals/run.py --group refusal --only scope-other-gender
  python evals/run.py --threshold 0.85             # exit 1 below this pass rate (CI)
  python evals/run.py --log                        # also append failures to evals/failure-log.md

Each case asserts on the tools called and the key facts in the answer, never on wording.
Every answer must also stream cleanly: HTTP 200, a finish event, [DONE], no error events and
nonempty text. Standard library only.
"""

import argparse
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from http.client import HTTPException

from cases import CASES, LABELS, Case
from truth import META, OUT as TRUTH_FILE, SOURCE_REVISION, content_hash, spec

HERE = Path(__file__).parent
RESULTS = HERE / "results"
FAILURE_LOG = HERE / "failure-log.md"


def fold(text: str) -> str:
    """Lowercase without accents or curly quotes, so 'Modrić' matches 'modric' and 'can’t' matches "can't"."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return plain.translate(str.maketrans("‘’“”", "''\"\"")).lower()


# ── Talking to the server ─────────────────────────────────────────────────────────────────

def ask(base_url: str, case: Case) -> dict:
    body = json.dumps({
        "scope": case.scope,
        "messages": [{"id": "u1", "role": "user", "parts": [{"type": "text", "text": case.question}]}],
    }).encode()
    request = urllib.request.Request(f"{base_url}/api/chat", data=body, headers={"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            status, raw = response.status, response.read().decode()
    except urllib.error.HTTPError as err:
        status, raw = err.code, err.read().decode()
    except (urllib.error.URLError, OSError, HTTPException, UnicodeError) as err:
        status, raw = 0, f"Request failed: {type(err).__name__}: {err}"
    return {"status": status, "raw": raw, "seconds": round(time.monotonic() - started, 1)}


def parse_stream(raw: str) -> dict:
    """The UI message stream: one JSON event per 'data:' line, ending with 'data: [DONE]'."""
    lines = [line[6:] for line in raw.splitlines() if line.startswith("data: ")]
    events, errors = [], []
    done = False
    for line in lines:
        if done:
            errors.append("event after [DONE]")
            continue
        if line == "[DONE]":
            done = True
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError("expected an event object with a type")
            events.append(event)
        except (ValueError, TypeError) as err:
            errors.append(f"malformed stream event: {err}")
    calls: dict[str, dict] = {}
    text = []
    for e in events:
        if e["type"] in ("tool-input-start", "tool-input-available", "tool-input-error"):
            if not all(isinstance(e.get(k), str) for k in ("toolCallId", "toolName")):
                errors.append("incomplete tool input event")
                continue
            calls[e["toolCallId"]] = {"tool": e["toolName"], "input": e.get("input"), "output": None,
                                      "error": e.get("errorText", "invalid tool input") if e["type"] == "tool-input-error" else None}
        elif e["type"] in ("tool-output-available", "tool-output-error", "tool-output-denied"):
            call = calls.get(e.get("toolCallId"))
            if call is None:
                errors.append("tool output without a matching input")
            elif e["type"] == "tool-output-available":
                call["output"] = e.get("output")
            else:
                call["error"] = e.get("errorText", "tool denied" if e["type"] == "tool-output-denied" else "tool failed")
        elif e["type"] == "text-delta":
            if isinstance(e.get("delta"), str):
                text.append(e["delta"])
            else:
                errors.append("text-delta without text")
        elif e["type"] in ("error", "abort"):
            errors.append(e.get("errorText", "stream aborted"))
    finishes = [e for e in events if e["type"] == "finish"]
    if len(finishes) > 1:
        errors.append("multiple finish events")
    return {
        "done": done,
        "finished": bool(finishes),
        "finish_reason": finishes[-1].get("finishReason") if finishes else None,
        "errors": errors,
        "calls": list(calls.values()),
        "text": "".join(text),
    }


# ── Scoring ───────────────────────────────────────────────────────────────────────────────

NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?!\w|\.\d)")


def numbers_in(text: str) -> list[tuple[float, int]]:
    """Every number in the text, with how many decimals it was written with."""
    found = []
    for match in NUMBER.findall(text):
        plain = match.replace(",", "")
        found.append((float(plain), len(plain.split(".")[1]) if "." in plain else 0))
    return found


def same_number(expected: float, value: float, decimals: int) -> bool:
    if float(expected).is_integer():
        return value == expected
    # A non-integer (xG) must be written with decimals, and agree to the precision shown.
    return decimals > 0 and abs(value - expected) <= 0.5 * 10 ** -decimals + 1e-9


def missing_numbers(expected: list[float], text: str) -> list[float]:
    """Expected numbers not found, each used once (so a 3-3 score needs two 3s)."""
    available = numbers_in(text)
    missing = []
    for want in expected:
        hit = next((i for i, (v, d) in enumerate(available) if same_number(want, v, d)), None)
        if hit is None:
            missing.append(want)
        else:
            available.pop(hit)
    return missing


def name_in(name: str, text: str) -> bool:
    """Match a surname or an explicit football name, never an arbitrary shared first name."""
    folded = fold(text)
    aliases = {
        "kylian mbappe lottin": ("mbappe",),
        "cristiano ronaldo dos santos aveiro": ("ronaldo",),
        "emilio nsue lopez": ("nsue",),
        "cody mathes gakpo": ("gakpo",),
        "daniel olmo carvajal": ("olmo",),
        "lautaro javier martinez": ("lautaro",),
        "neymar da silva santos junior": ("neymar",),
        "alexandra morgan carrasco": ("morgan",),
        "esther gonzalez rodriguez": ("esther gonzalez", "esther"),
        "lionel andres messi cuccittini": ("messi",),
        "rodrigo hernandez cascante": ("rodri", "rodrigo hernandez"),
    }
    key = fold(name)
    choices = aliases.get(key, (key, key.split()[-1]))
    return any(re.search(rf"\b{re.escape(alias)}\b", folded) for alias in choices)


def tournament_pattern(key: str) -> str:
    year = LABELS[key].split()[-1]
    family = {
        "43": r"(?:fifa\s+)?world\s+cup|wc",
        "55": r"(?:uefa\s+)?euro(?:pean\s+championships)?",
        "1267": r"african?\s+cup\s+of\s+nations|afcon",
        "223": r"copa\s+america",
        "72": r"(?:fifa\s+)?women'?s\s+world\s+cup|wwc",
        "53": r"(?:uefa\s+)?women'?s\s+euro|women'?s\s+european\s+championships|weuro",
    }[key.split(":")[0]]
    return rf"\b(?:(?:{family})\s*{year}|{year}\s+(?:{family}))\b"


def fact_context(case: Case, fact: dict, text: str) -> str:
    """Keep entity/tournament claims together, including the relevant markdown table column.

    This is a deterministic rubric for the English evals, not a general semantic judge.
    It prevents a correct number elsewhere in the answer from rescuing a swapped table row.
    """
    specs = [spec(f) for f in case.facts]
    need_tournament = case.scope.startswith("all:") or len({f["tournament"] for f in specs}) > 1
    players = {f["player"] for f in specs if "player" in f}
    need_player = len(players) > 1 and "player" in fact["spec"]
    if not need_tournament and not need_player:
        return text
    target = fact["spec"]
    stat = target.get("stat", "goals")
    metric = {"goals": r"goals?|scored", "shots": r"shots?|attempts?", "xg": r"xg|expected goals",
              "passes_completed": r"completed|completion", "key_passes": r"key passes|chances"}.get(stat, stat)
    lines = text.splitlines()
    headers, heading_tournament, contexts = None, None, []
    for index, line in enumerate(lines):
        folded = fold(line)
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if "|" in line else None
        if cells and index + 1 < len(lines) and re.fullmatch(r"[\s|:-]+", lines[index + 1]):
            headers = cells
            continue
        if re.fullmatch(r"[\s|:-]+", line):
            continue
        if line.lstrip().startswith("#"):
            heading_tournament = next((k for k in LABELS if re.search(tournament_pattern(k), folded)), None)
        # Separate ordinary prose clauses too: a correct number belonging to another
        # tournament/player on the same line must not rescue an incorrect claim.
        units = [line] if cells else re.split(r";|(?<=[.!?])\s+|,\s+|\s+(?:and|while|whereas|versus|vs\.?)\s+", line)
        active_tournament = heading_tournament
        active_player = None
        for unit in units:
            mentioned_tournaments = [k for k in LABELS if re.search(tournament_pattern(k), fold(unit))]
            if mentioned_tournaments:
                active_tournament = target["tournament"] if target["tournament"] in mentioned_tournaments else mentioned_tournaments[0]
            mentioned_players = [p for p in players if name_in(p, unit)]
            if mentioned_players:
                active_player = target.get("player") if target.get("player") in mentioned_players else mentioned_players[0]
            if need_tournament and active_tournament != target["tournament"]:
                continue
            if need_player and active_player != target["player"]:
                continue
            if cells and headers and len(headers) == len(cells):
                column = next((i for i, h in enumerate(headers) if re.search(metric, fold(h))), None)
                contexts.append(cells[column] if column is not None else unit)
            else:
                contexts.append(unit)
    return "\n".join(contexts)


def check_similar(case: Case, calls: list[dict]) -> list[str]:
    want = case.similar
    done = [c for c in calls if c["tool"] == "findSimilarPlayers" and c["output"] is not None]
    if not done:
        return ["no successful findSimilarPlayers call"]
    call = done[-1]
    out, problems = call["output"], []
    reference, players = out.get("reference"), out.get("players", [])
    if not players:
        problems.append("style search returned no players")
    if want.reference and not (reference and fold(want.reference) in fold(reference["name"])):
        problems.append(f"reference player should match {want.reference!r}, got {reference and reference['name']!r}")
    if want.reference_tournament and (reference or {}).get("tournament") != LABELS[want.reference_tournament]:
        problems.append(f"reference profile should be {LABELS[want.reference_tournament]}, got {(reference or {}).get('tournament')}")
    if want.choice and (reference or {}).get("choice") != want.choice:
        problems.append(f"profile choice should be {want.choice!r}, got {(reference or {}).get('choice')!r}")
    if want.result_tournaments:
        allowed = {LABELS[k] for k in want.result_tournaments}
        outside = sorted({p["tournament"] for p in players} - allowed)
        if outside:
            problems.append(f"results from other tournaments: {outside}")
    if want.positions:
        wrong = sorted({p["position"] for p in players} - set(want.positions))
        if wrong:
            problems.append(f"results in other position groups: {wrong} (wanted {list(want.positions)})")
    if want.description_mentions and not re.search(want.description_mentions, call["input"].get("description") or "", re.I):
        problems.append(f"description {call['input'].get('description')!r} should match /{want.description_mentions}/")
    return problems


def score(case: Case, response: dict, truth: dict) -> list[str]:
    if response["status"] != 200:
        return [f"HTTP {response['status']}: {response['raw'][:200]}"]
    stream = parse_stream(response["raw"])
    response["stream"] = stream
    problems = []
    if not (stream["finished"] and stream["done"]):
        problems.append("stream did not finish (no finish event or [DONE])")
    problems += [f"stream error: {e}" for e in stream["errors"]]
    if stream["finish_reason"] not in (None, "stop"):
        problems.append(f"abnormal finish: {stream['finish_reason']}")
    problems += [f"unfinished {c['tool']} call" for c in stream["calls"] if c["output"] is None and not c["error"]]
    if not stream["text"].strip():
        problems.append("empty answer")

    called = Counter(c["tool"] for c in stream["calls"])
    successful = Counter(c["tool"] for c in stream["calls"] if c["output"] is not None and not c["error"])
    problems += [f"expected a successful {t} call" for t in case.tools if not successful[t]]
    problems += [f"should not call {t}" for t in case.forbid_tools if called[t]]
    if case.no_tools and called:
        problems.append(f"should answer without tools, called {dict(called)}")

    text = stream["text"]
    facts = truth.get(case.id, [])
    if len(facts) != len(case.facts):
        problems.append("missing ground truth for this case")
    evidence = "\n".join(json.dumps(c["output"].get("rows", []), ensure_ascii=False)
                         for c in stream["calls"] if c["tool"] == "queryStats" and isinstance(c["output"], dict))
    for fact in facts:
        context = fact_context(case, fact, text)
        missing = missing_numbers(fact["numbers"], context)
        if missing:
            problems.append(f"missing {missing} (truth: {fact['says']})")
        absent = [n for n in fact["names"] if not name_in(n, text)]
        if absent:
            problems.append(f"missing names {absent} (truth: {fact['says']})")
        # Truth stores xG to two decimals; SQL may correctly return the raw four-decimal sum.
        numeric_evidence = (" ".join(str(round(v, 2)) for v, _ in numbers_in(evidence))
                            if fact["spec"].get("stat") == "xg" else evidence)
        if missing_numbers(fact["numbers"], numeric_evidence):
            problems.append(f"SQL results do not support the expected numbers (truth: {fact['says']})")
    if case.similar:
        problems += check_similar(case, stream["calls"])
    folded = fold(text)
    problems += [f"answer should match /{p}/" for p in case.mentions if not re.search(p, folded, re.I)]
    problems += [f"answer must not match /{p}/" for p in case.forbids if re.search(p, folded, re.I)]
    return problems


# ── Main ──────────────────────────────────────────────────────────────────────────────────

def load_truth() -> dict:
    if not META.exists():
        sys.exit("Ground truth provenance is missing. Run: python evals/truth.py")
    meta = json.loads(META.read_text(encoding="utf-8"))
    if (meta.get("source_revision") != SOURCE_REVISION
            or meta.get("generator_sha256") != content_hash(HERE / "truth.py")
            or not TRUTH_FILE.exists() or meta.get("truth_sha256") != content_hash(TRUTH_FILE)):
        sys.exit("Ground truth provenance is out of date. Run: python evals/truth.py")
    truth = json.loads(TRUTH_FILE.read_text(encoding="utf-8")) if TRUTH_FILE.exists() else {}
    stale = [c.id for c in CASES if [spec(f) for f in c.facts] != [f["spec"] for f in truth.get(c.id, [])]]
    if stale:
        sys.exit(f"Ground truth is missing or out of date for: {', '.join(stale)}. Run: python evals/truth.py")
    return truth


def loaded_scopes(base_url: str) -> set[str]:
    try:
        with urllib.request.urlopen(f"{base_url}/api/health", timeout=30) as response:
            health = json.load(response)
    except (urllib.error.URLError, OSError) as err:
        sys.exit(f"Server not reachable at {base_url}: {err}")
    tournaments = health.get("tournaments", [])
    return {t["key"] for t in tournaments} | {f"all:{t['gender']}" for t in tournaments}


def report(results: list[dict], threshold: float, model: str) -> str:
    passed = sum(r["passed"] for r in results)
    lines = [f"**{passed}/{len(results)} passed ({passed / len(results):.0%})**, threshold {threshold:.0%}, model `{model}`", "",
             "| Group | Passed |", "|---|---|"]
    for group in ("exact", "retrieval", "routing", "refusal"):
        rows = [r for r in results if r["group"] == group]
        if rows:
            lines.append(f"| {group} | {sum(r['passed'] for r in rows)}/{len(rows)} |")
    failures = [r for r in results if not r["passed"]]
    if failures:
        lines += ["", "| Case | Scope | Problems | Tools called |", "|---|---|---|---|"]
        for r in failures:
            problems = "<br>".join(p.replace("|", "\\|") for p in r["problems"])
            lines.append(f"| `{r['id']}` | {r['scope']} | {problems} | {', '.join(r['tools']) or 'none'} |")
    return "\n".join(lines) + "\n"


def append_failure_log(results: list[dict], summary_line: str):
    failures = [r for r in results if not r["passed"]]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entry = [f"\n## {stamp}: {summary_line}\n"]
    for r in failures:
        entry.append(f"- **{r['id']}** ({r['group']}, {r['scope']}): {r['question']}")
        entry += [f"  - {p[:200]}" for p in r["problems"]]
        entry.append(f"  - answer: {r['answer'][:300].replace(chr(10), ' ')}")
    if not failures:
        entry.append("- no failures")
    with FAILURE_LOG.open("a", encoding="utf-8") as f:
        f.write("\n".join(entry) + "\n")


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # player names on a Windows console
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=os.environ.get("SCOUTGPT_BASE_URL", "http://localhost:3000"))
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--group", choices=["exact", "retrieval", "routing", "refusal"])
    parser.add_argument("--threshold", type=float, default=0.0, help="minimum pass rate, e.g. 0.85")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--log", action="store_true", help="append failures to evals/failure-log.md")
    args = parser.parse_args()
    if not math.isfinite(args.threshold) or not 0 <= args.threshold <= 1:
        parser.error("--threshold must be between 0 and 1")
    if args.concurrency < 1:
        parser.error("--concurrency must be positive")

    truth = load_truth()
    cases = [c for c in CASES if (not args.group or c.group == args.group)
             and (not args.only or c.id in args.only.split(","))]
    if not cases:
        sys.exit("No cases selected.")
    scopes = loaded_scopes(args.base_url)
    unloaded = sorted({c.scope for c in cases} - scopes)
    if unloaded:
        sys.exit(f"Required scopes are not loaded: {unloaded}. Restore the complete eval snapshot first.")

    def run(case: Case) -> dict:
        response = ask(args.base_url, case)
        try:
            problems = score(case, response, truth)
        except Exception as err:
            problems = [f"Malformed response: {type(err).__name__}: {err}"]
        stream = response.get("stream", {})
        result = {
            "id": case.id, "group": case.group, "scope": case.scope, "question": case.question,
            "passed": not problems, "problems": problems, "seconds": response["seconds"],
            "tools": [c["tool"] for c in stream.get("calls", [])],
            "calls": stream.get("calls", []), "answer": stream.get("text", ""),
            "http_status": response["status"], "finish_reason": stream.get("finish_reason"),
            "stream_errors": stream.get("errors", []),
        }
        if problems:
            result["raw"] = response["raw"]  # Preserve failed inputs and protocol details for diagnosis.
        print(f"{'PASS' if not problems else 'FAIL'}  {case.id} ({response['seconds']}s)"
              + "".join(f"\n      - {p}" for p in problems), flush=True)
        return result

    with ThreadPoolExecutor(args.concurrency) as pool:
        results = list(pool.map(run, cases))

    model = os.environ.get("CHAT_MODEL") or "gpt-5.4-mini (default)"
    rate = sum(r["passed"] for r in results) / len(results)
    markdown = report(results, args.threshold, model)
    print("\n" + markdown)

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "latest.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    (RESULTS / "latest.md").write_text(markdown, encoding="utf-8")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("## Eval results\n\n" + markdown)
    if args.log:
        append_failure_log(results, markdown.splitlines()[0].replace("**", ""))

    if rate < args.threshold:
        sys.exit(f"Pass rate {rate:.0%} is below the threshold {args.threshold:.0%}.")


if __name__ == "__main__":
    main()
