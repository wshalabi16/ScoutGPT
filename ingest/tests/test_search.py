import pytest

import search


class Cursor:
    def __init__(self, results):
        self.results = iter(results)
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, sql, params):
        self.statements.append((sql, params))

    def fetchall(self):
        return next(self.results)


def database(monkeypatch, results):
    cursor = Cursor(results)

    class Connection:
        def __init__(self, scope):
            cursor.scope = scope

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def cursor(self):
            return cursor

    monkeypatch.setattr(search, "get_conn", Connection)
    return cursor


def test_style_search_scopes_the_tournament_and_normalizes_roles(monkeypatch):
    cur = database(monkeypatch, [[]])
    monkeypatch.setattr(search, "embed_texts", lambda texts: [[0.1]])
    assert search.search("presses opponents", None, 5, [" striker ", "STRIKER"], 43, 106) == []
    sql, params = cur.statements[0]
    assert "pp.competition_id = %(competition)s" in sql
    assert "pp.season_id = %(season)s" in sql
    assert params["competition"] == 43 and params["season"] == 106
    assert params["positions"] == ["Striker"]
    assert cur.scope == "43:106"


def test_like_search_needs_no_embedding_call_and_scopes_both_queries(monkeypatch):
    cur = database(monkeypatch, [[(7, "Toni Kroos", "[0.1]")], []])
    monkeypatch.setattr(search, "embed_texts", lambda texts: pytest.fail("Should reuse the player's vector"))
    search.search(None, "Toni Kroos", 5)
    assert len(cur.statements) == 2
    for sql, params in cur.statements:
        assert "pp.competition_id = %(competition)s" in sql
        assert params["competition"] == 43 and params["season"] == 3
    assert cur.statements[-1][1]["exclude"] == 7


def test_ambiguous_partial_name_is_not_arbitrarily_selected(monkeypatch):
    cur = database(monkeypatch, [[(7, "Player One", "[0.1]"), (8, "Player Two", "[0.2]")]])
    with pytest.raises(ValueError, match="Ambiguous player name"):
        search.search(None, "Player", 5)
    assert len(cur.statements) == 1


def test_exact_name_wins_over_other_partial_matches(monkeypatch):
    cur = database(monkeypatch, [[(7, "Player", "[0.1]"), (8, "Player Two", "[0.2]")], []])
    search.search(None, "player", 5)
    assert cur.statements[-1][1]["exclude"] == 7


def test_name_wildcards_are_treated_literally(monkeypatch):
    cur = database(monkeypatch, [[(7, "Name_%", "[0.1]")], []])
    search.search(None, "Name_%", 5)
    assert cur.statements[0][1]["pattern"] == "%Name\\_\\%%"


@pytest.mark.parametrize("query,like,k,positions", [
    (None, None, 5, None), (" ", None, 5, None), ("style", "Player", 5, None),
    ("style", None, 0, None), ("style", None, -1, None), ("style", None, 51, None),
    ("style", None, 5, ["not a role"]),
])
def test_bad_inputs_fail_before_connecting_or_calling_openai(monkeypatch, query, like, k, positions):
    monkeypatch.setattr(search, "get_conn", lambda scope: pytest.fail("Unexpected database connection"))
    monkeypatch.setattr(search, "embed_texts", lambda texts: pytest.fail("Unexpected API call"))
    with pytest.raises(ValueError):
        search.search(query, like, k, positions)


def test_search_uses_readonly_url_and_readonly_transactions(monkeypatch):
    monkeypatch.setattr(search, "load_dotenv", lambda *a: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql://admin:example@localhost/db")
    monkeypatch.setenv("READONLY_DATABASE_URL", "postgresql://reader:example@localhost/db")
    calls = []
    monkeypatch.setattr(search.psycopg, "connect", lambda url, **kwargs: calls.append((url, kwargs)))
    search.get_conn("43:3")
    assert calls[0][0] == "postgresql://reader:example@localhost/db"
    assert "default_transaction_read_only=on" in calls[0][1]["options"]
    assert "statement_timeout=5000" in calls[0][1]["options"]
    assert "scoutgpt.scope=43:3" in calls[0][1]["options"]
