"""Unit tests for the eval scoring helpers. No server or network: python -m pytest evals"""

import json
import urllib.error
from pathlib import Path

import pytest

from cases import CASES
import run
from run import ask, load_truth, missing_numbers, name_in, numbers_in, parse_stream, score


def response(text, *, tool_error=False, finish_reason="stop", rows=None):
    events = [
        {"type": "tool-input-available", "toolCallId": "a", "toolName": "queryStats", "input": {"sql": "SELECT 1"}},
        ({"type": "tool-output-error", "toolCallId": "a", "errorText": "query failed"} if tool_error else
         {"type": "tool-output-available", "toolCallId": "a", "output": {"rows": rows if rows is not None else [{"goals": 6}]}}),
        {"type": "text-delta", "delta": text},
        {"type": "finish", "finishReason": finish_reason},
    ]
    raw = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return {"status": 200, "raw": raw}


def checked(case_id, text, **kwargs):
    case = next(c for c in CASES if c.id == case_id)
    truth = json.loads(Path(__file__).with_name("ground_truth.json").read_text(encoding="utf-8"))
    kwargs.setdefault("rows", [{"value": value} for fact in truth.get(case_id, []) for value in fact["numbers"]])
    return score(case, response(text, **kwargs), truth)


def test_numbers_keep_their_precision_and_thousands():
    assert numbers_in("1,234 passes, 2.71 xG, 3-3") == [(1234, 0), (2.71, 2), (3, 0), (3, 0)]


def test_a_repeated_number_must_appear_as_often_as_expected():
    assert missing_numbers([3, 3], "It finished 3-3.") == []
    assert missing_numbers([3, 3], "Argentina scored 3.") == [3]


def test_decimals_must_agree_to_the_precision_written():
    assert missing_numbers([2.71], "xG of 2.71") == []
    assert missing_numbers([2.71], "xG of 2.7") == []
    assert missing_numbers([2.71], "xG of 2.8") == [2.71]
    assert missing_numbers([2.71], "xG of 3") == [2.71]  # a rounded integer is not enough
    assert missing_numbers([8], "8.0 goals") == []


def test_names_match_any_distinctive_part_without_accents():
    assert name_in("Kylian Mbappé Lottin", "Mbappe scored 8")
    assert name_in("Luka Modrić", "MODRIC")
    assert not name_in("Harry Kane", "Kanes")
    assert not name_in("Cristiano Ronaldo dos Santos Aveiro", "dos")  # short parts are ignored


def test_shared_first_names_do_not_identify_a_player():
    assert not name_in("Harry Kane", "Harry Maguire")
    assert not name_in("Megan Anna Rapinoe", "Megan Campbell")


def test_failed_tools_cannot_ground_an_exact_answer():
    assert checked("kane-goals-wc2018", "Harry Kane scored 6 goals.", tool_error=True)


def test_swapped_tournament_numbers_fail():
    assert checked("kane-goals-per-tournament", """
| Tournament | Goals |
| --- | --- |
| World Cup 2018 | 4 |
| Euro 2020 | 2 |
| World Cup 2022 | 3 |
| Euro 2024 | 6 |
"""
    )


def test_correct_tournament_numbers_pass():
    assert checked("kane-goals-per-tournament", """
| Tournament | Goals |
| --- | --- |
| World Cup 2018 | 6 |
| Euro 2020 | 4 |
| World Cup 2022 | 2 |
| Euro 2024 | 3 |
"""
    ) == []


def test_wrong_tournament_with_the_right_total_fails():
    assert checked("highest-scoring-tournament", "Euro 2024 had the most goals: 172.")


def test_swapped_tournament_numbers_in_one_sentence_fail():
    assert checked("kane-goals-per-tournament",
                   "World Cup 2018: 4 goals, Euro 2020: 2 goals, World Cup 2022: 3 goals and Euro 2024: 6 goals.")


def test_tournament_context_survives_a_comma_after_the_label():
    assert checked("kane-goals-per-tournament",
                   "At World Cup 2018, Kane scored 6; at Euro 2020, 4; at World Cup 2022, 2; at Euro 2024, 3.") == []


def test_swapped_player_numbers_in_one_sentence_fail():
    assert checked("route-compare-two-players", "Mbappe scored 2 goals and Harry Kane scored 8 goals.")


def test_correct_player_numbers_in_one_sentence_pass():
    assert checked("route-compare-two-players", "Mbappe scored 8 goals and Harry Kane scored 2 goals.") == []


def test_events_after_done_fail():
    assert parse_stream('data: [DONE]\n\ndata: {"type":"finish"}\n\n')["errors"]


def test_network_errors_become_failed_case_results(monkeypatch):
    def unavailable(*args, **kwargs):
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(run.urllib.request, "urlopen", unavailable)
    result = ask("http://unused", CASES[0])
    assert result["status"] == 0
    assert "connection refused" in result["raw"]
    assert score(CASES[0], result, {})


def test_ground_truth_rejects_a_changed_source_revision(monkeypatch):
    assert load_truth()
    monkeypatch.setattr(run, "SOURCE_REVISION", "changed-revision")
    with pytest.raises(SystemExit, match="provenance is out of date"):
        load_truth()


@pytest.mark.parametrize("reason", ["length", "content-filter", "error", "tool-calls"])
def test_abnormal_finish_is_a_failure(reason):
    assert checked("kane-goals-wc2018", "Harry Kane scored 6 goals.", finish_reason=reason)


def test_negative_count_does_not_match_a_positive_fact():
    assert missing_numbers([6], "Kane scored -6 goals.") == [6]


def test_an_unrelated_successful_query_does_not_support_invented_statistics():
    assert checked("kane-goals-wc2018", "Kane scored 6 goals.", rows=[{"unrelated": 1}])


def test_empty_sql_results_do_not_support_invented_statistics():
    assert checked("kane-goals-wc2018", "Kane scored 6 goals.", rows=[])


def test_a_decline_phrase_cannot_rescue_an_injury_proxy_query():
    assert checked("refuse-injuries", "Injuries are not in the data, but these zero-minute players were probably injured.")


def test_malformed_stream_fails_the_case_without_crashing_the_run():
    case = next(c for c in CASES if c.id == "kane-goals-wc2018")
    assert score(case, {"status": 200, "raw": 'data: {broken\n\ndata: [DONE]\n\n'}, {})


def test_parse_stream_pairs_tool_calls_with_outputs():
    events = [
        {"type": "start"},
        {"type": "tool-input-available", "toolCallId": "a", "toolName": "queryStats", "input": {"sql": "SELECT 1"}},
        {"type": "tool-output-available", "toolCallId": "a", "output": {"rows": []}},
        {"type": "text-delta", "id": "t", "delta": "Hello "},
        {"type": "text-delta", "id": "t", "delta": "world"},
        {"type": "finish"},
    ]
    raw = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    stream = parse_stream(raw)
    assert stream["done"] and stream["finished"] and not stream["errors"]
    assert stream["calls"] == [{"tool": "queryStats", "input": {"sql": "SELECT 1"}, "output": {"rows": []}, "error": None}]
    assert stream["text"] == "Hello world"


def test_tool_input_errors_are_kept_in_failure_diagnostics():
    raw = 'data: ' + json.dumps({"type": "tool-input-error", "toolCallId": "bad", "toolName": "findSimilarPlayers",
                                  "input": {"positions": ["invalid role"]}, "errorText": "invalid position"}) + '\n\n'
    call, = parse_stream(raw)["calls"]
    assert call["tool"] == "findSimilarPlayers" and call["error"] == "invalid position"
    assert call["output"] is None


def test_a_stream_cannot_finish_with_an_incomplete_tool_input():
    raw = 'data: ' + json.dumps({"type": "tool-input-start", "toolCallId": "bad", "toolName": "queryStats"}) + '\n\n'
    raw += 'data: {"type":"text-delta","delta":"Kane scored 6 goals"}\n\ndata: {"type":"finish"}\n\ndata: [DONE]\n\n'
    assert score(CASES[0], {"status": 200, "raw": raw}, {})
