from types import SimpleNamespace

import pytest

import embeddings
from embeddings import EMBED_DIM, MIN_MINUTES, build_profiles, describe, percentile_rank


def player(pid, group, minutes=450, **stats):
    base = {
        "player_id": pid, "position_group": group, "minutes_played": minutes,
        "passes_attempted": 200, "passes_completed": 170, "progressive_passes": 10,
        "progressive_carries": 5, "dribbles_completed": 2, "key_passes": 3, "shots": 4,
        "xg": 0.5, "pressures": 60, "tackles": 5, "interceptions": 5,
    }
    base.update(stats)
    return base


def test_percentile_rank_counts_ties_as_half():
    assert percentile_rank([1, 2, 3, 4], 4) == pytest.approx(87.5)
    assert percentile_rank([0, 0, 0, 0], 0) == pytest.approx(50.0)


def test_players_below_min_minutes_get_no_profile():
    rows = [player(1, "Striker"), player(2, "Striker", minutes=MIN_MINUTES - 1)]
    ids = [r["player_id"] for r, _ in build_profiles(rows)]
    assert ids == [1]


def test_compared_within_position_group_not_across():
    # The striker shoots far less than the centre-backs but most of any striker.
    rows = [player(i, "Centre-back", shots=50) for i in range(1, 5)]
    rows += [player(10, "Striker", shots=8), player(11, "Striker", shots=1),
             player(12, "Striker", shots=1), player(13, "Striker", shots=1)]
    text = dict((r["player_id"], t) for r, t in build_profiles(rows))[10]
    assert "shoots often" in text
    assert "strikers" in text


def test_goalkeepers_only_described_by_distribution():
    rows = [player(i, "Goalkeeper", shots=i, pressures=i * 10) for i in range(1, 6)]
    for _, text in build_profiles(rows):
        assert "shoot" not in text
        assert "press" not in text


def test_name_and_team_not_in_profile_text():
    row = player(1, "Winger", player_name="Eden Hazard", team_name="Belgium")
    (_, text), = build_profiles([row])
    assert "Hazard" not in text and "Belgium" not in text


def test_exact_minutes_threshold_is_included():
    assert len(build_profiles([player(1, "Striker", minutes=MIN_MINUTES)])) == 1


@pytest.mark.parametrize("minutes", [None, float("nan"), float("inf")])
def test_missing_or_nonfinite_minutes_do_not_get_profiles(minutes):
    assert build_profiles([player(1, "Striker", minutes=minutes)]) == []


def test_percentiles_use_per90_instead_of_raw_totals():
    rows = [player(1, "Striker", minutes=180, shots=6)]
    rows += [player(i, "Striker", minutes=900, shots=10) for i in range(2, 11)]
    text = dict((r["player_id"], t) for r, t in build_profiles(rows))[1]
    assert "shoots often" in text


def test_comparison_groups_are_scoped_to_the_tournament():
    rows = [player(i, "Striker", competition_id=43, season_id=3, shots=i) for i in range(1, 5)]
    expected = dict((r["player_id"], t) for r, t in build_profiles(rows))[4]
    rows += [player(i, "Striker", competition_id=43, season_id=106, shots=100) for i in range(5, 25)]
    actual = dict((r["player_id"], t) for r, t in build_profiles(rows))[4]
    assert actual == expected


def test_defensive_attempts_are_not_described_as_successful_ball_wins():
    text = describe("Defensive midfielder", {"defensive_actions": 95})
    assert "attempts tackles and interceptions" in text
    assert "wins the ball" not in text


def test_percentile_rank_rejects_an_empty_group():
    with pytest.raises(ValueError, match="empty comparison group"):
        percentile_rank([], 1)


def mock_embedding_response(monkeypatch, data):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(data=data)

    client = SimpleNamespace(embeddings=SimpleNamespace(create=create))
    monkeypatch.setattr(embeddings, "_get_client", lambda: client)
    return calls


def test_embedding_indices_keep_vectors_aligned_with_inputs(monkeypatch):
    first, second = [0.1] * EMBED_DIM, [0.2] * EMBED_DIM
    calls = mock_embedding_response(monkeypatch, [
        SimpleNamespace(index=1, embedding=second), SimpleNamespace(index=0, embedding=first),
    ])
    assert embeddings.embed_texts(["first", "second"]) == [first, second]
    assert calls[0]["dimensions"] == EMBED_DIM


def test_partial_embedding_response_is_rejected(monkeypatch):
    mock_embedding_response(monkeypatch, [SimpleNamespace(index=0, embedding=[0.1] * EMBED_DIM)])
    with pytest.raises(ValueError, match="one vector per input"):
        embeddings.embed_texts(["first", "second"])


@pytest.mark.parametrize("vector", [[0.1], [0.0] * EMBED_DIM, [float("nan")] * EMBED_DIM])
def test_invalid_embedding_vectors_are_rejected(monkeypatch, vector):
    mock_embedding_response(monkeypatch, [SimpleNamespace(index=0, embedding=vector)])
    with pytest.raises(ValueError, match="invalid vector"):
        embeddings.embed_texts(["first"])


def test_short_embedding_batch_cannot_delete_existing_profiles(monkeypatch):
    statements = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, params):
            statements.append(sql)

        def fetchall(self):
            return [player(1, "Striker")]

    class Connection:
        def cursor(self, **kwargs):
            return Cursor()

    monkeypatch.setattr(embeddings, "embed_texts", lambda texts: [])
    with pytest.raises(ValueError):
        embeddings.generate_profiles_and_embed(Connection(), 43, 3)
    assert not any("DELETE" in sql for sql in statements)
