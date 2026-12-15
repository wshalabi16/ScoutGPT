import os
import re
from pathlib import Path

import psycopg
import pytest


def test_progression_sql_is_identical_for_fresh_and_migrated_databases():
    root = Path(__file__).resolve().parents[2]
    pattern = r"CREATE OR REPLACE FUNCTION is_progressive\(.*?\$\$;"
    definitions = [
        re.search(pattern, (root / path).read_text(encoding="utf-8"), re.S).group()
        for path in ["db/schema.sql", "db/migrations/002_positions_and_progression.sql",
                     "db/migrations/003_progression_metres.sql"]
    ]
    assert definitions[0] == definitions[1] == definitions[2]


@pytest.fixture(scope="module")
def database():
    url = os.environ.get("SCOUTGPT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set SCOUTGPT_TEST_DATABASE_URL to run read-only PostgreSQL function tests.")
    with psycopg.connect(url, options="-c default_transaction_read_only=on") as conn:
        yield conn


@pytest.mark.parametrize("coordinates,expected", [
    ((10, 40, 44, 40), False),  # 29.75 metres, not 34 metres
    ((10, 40, 45, 40), True),
    ((50, 40, 67, 40), False),  # 14.875 metres across halves
    ((50, 40, 68, 40), True),
    ((70, 40, 81, 40), False),  # 9.625 metres in the opponent's half
    ((70, 40, 82, 40), True),
    ((61, 0, 59, 40), False),   # crossing backwards must not use the 10m zone
    ((60, 40, 72, 40), True),
    ((70, 40, 70, 40), False),
    ((70, 40, 50, 40), False),
    ((None, 40, 80, 40), False),
    ((-1, 40, 80, 40), False),
])
def test_progression_thresholds_in_metres(database, coordinates, expected):
    with database.cursor() as cur:
        cur.execute("SELECT is_progressive(%s, %s, %s, %s)", coordinates)
        assert cur.fetchone()[0] is expected
