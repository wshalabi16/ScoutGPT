import os

import psycopg
import pytest

import embeddings


def test_failed_profile_insert_preserves_old_profiles_on_autocommit(monkeypatch):
    url = os.environ.get("SCOUTGPT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set SCOUTGPT_TEST_DATABASE_URL for the temporary-table transaction test.")
    # Only session-local temporary tables are written. Public tables are read.
    with psycopg.connect(url, autocommit=True) as conn:
        row = conn.execute(
            "SELECT player_id, competition_id, season_id FROM public.player_tournament_stats "
            "WHERE minutes_played >= 180 AND position_group IS NOT NULL LIMIT 1"
        ).fetchone()
        if not row:
            pytest.skip("This integration fixture needs one eligible player.")
        player, competition, season = row
        conn.execute(
            "CREATE TEMP TABLE player_tournament_stats AS SELECT * FROM public.player_tournament_stats "
            "WHERE player_id = %s AND competition_id = %s AND season_id = %s", row,
        )
        conn.execute(
            "CREATE TEMP TABLE player_profiles (player_id integer CHECK (player_id < 0), "
            "competition_id integer, season_id integer, profile_text text, embedding vector(1536))"
        )
        conn.execute(
            "INSERT INTO pg_temp.player_profiles VALUES (-1, %s, %s, 'old profile', NULL)",
            (competition, season),
        )
        monkeypatch.setattr(
            embeddings, "embed_texts", lambda texts: [[0.1] * embeddings.EMBED_DIM for _ in texts],
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            embeddings.generate_profiles_and_embed(conn, competition, season)
        assert conn.execute("SELECT profile_text FROM pg_temp.player_profiles").fetchall() == [("old profile",)]
