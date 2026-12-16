import os

import psycopg
import pytest
from psycopg import sql

import embeddings


def test_failed_profile_insert_preserves_old_profiles_on_autocommit(monkeypatch):
    url = os.environ.get("SCOUTGPT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set SCOUTGPT_TEST_DATABASE_URL for the temporary-table transaction test.")
    # Only session-local temporary tables are written. Public tables are read.
    with psycopg.connect(url, autocommit=True) as conn:
        # The read-only role now needs a scope even for fixture reads; otherwise
        # RLS returns no players and silently skips this rollback regression.
        # Session-level SET: under autocommit, SET LOCAL would expire immediately.
        tournament = conn.execute(
            "SELECT competition_id, season_id FROM public.tournaments ORDER BY last_match_date DESC LIMIT 1"
        ).fetchone()
        if not tournament:
            pytest.skip("This integration fixture needs one ready tournament.")
        conn.execute(sql.SQL("SET scoutgpt.scope = {}").format(sql.Literal(f"{tournament[0]}:{tournament[1]}")))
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
