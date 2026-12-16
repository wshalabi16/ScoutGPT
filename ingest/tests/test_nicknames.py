import pandas as pd

import pipeline


def test_lineup_nicknames_update_existing_players_without_creating_appearances(monkeypatch):
    frame = pd.DataFrame([
        {"player_id": 1, "player_name": "Pedro González López", "player_nickname": " Pedri "},
        {"player_id": 2, "player_name": "Another Player", "player_nickname": None},
        {"player_id": 3, "player_nickname": float("nan")},
        {"player_id": 4, "player_nickname": ""},
    ])
    monkeypatch.setattr(pipeline.sb, "lineups", lambda **kwargs: {"Spain": frame})

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def executemany(self, statement, rows):
            self.statement, self.rows = statement, rows

    cursor = Cursor()

    class Connection:
        committed = False

        def cursor(self):
            return cursor

        def commit(self):
            self.committed = True

    conn = Connection()
    pipeline.load_player_nicknames(conn, 123)
    assert cursor.rows == [("Pedri", 1, "Pedri")]
    assert cursor.statement.startswith("UPDATE players")
    assert conn.committed
