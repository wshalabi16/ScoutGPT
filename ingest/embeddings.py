"""
Player style profiles for similarity search.

Each player with at least MIN_MINUTES is described by per-90 stats ranked against
players in the same position group at the same tournament (e.g. a centre-back's
passing is compared with other centre-backs). Name and team are deliberately left
out of the embedded text so that similarity reflects playing style, not nationality.
Players below MIN_MINUTES get no profile: their per-90 numbers are too noisy.
"""

import math
import os
from dataclasses import dataclass
from typing import Callable, Optional

import psycopg
from openai import OpenAI
from psycopg.rows import dict_row
from tqdm import tqdm

EMBED_MODEL = "text-embedding-3-small"
EMBED_DIM = 1536
MIN_MINUTES = 180

TOP_10, TOP_25, BOTTOM_25 = 90, 75, 25

_client: Optional[OpenAI] = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is not set. "
                "Add it to your .env file or pass --no-embed to skip embedding."
            )
        _client = OpenAI(api_key=api_key)
    return _client


def _per90(field: str) -> Callable[[dict], float]:
    return lambda r: float(r[field]) * 90 / float(r["minutes_played"])


@dataclass(frozen=True)
class Metric:
    name: str
    value: Callable[[dict], float]
    high: str
    low: Optional[str]  # None when being low is not a meaningful trait


METRICS = [
    Metric("passes", _per90("passes_attempted"),
           "very involved in build-up with a high passing volume",
           "rarely involved in build-up play"),
    Metric("pass_accuracy",
           lambda r: r["passes_completed"] / r["passes_attempted"] if r["passes_attempted"] else 0.0,
           "completes a high proportion of passes",
           "has a low pass completion rate"),
    Metric("progressive_passes", _per90("progressive_passes"),
           "progresses the ball upfield with passes",
           "rarely plays passes that move the ball upfield"),
    Metric("progressive_carries", _per90("progressive_carries"),
           "carries the ball upfield into advanced areas",
           "rarely carries the ball upfield"),
    Metric("dribbles", _per90("dribbles_completed"),
           "beats opponents one-on-one with dribbles",
           None),
    Metric("key_passes", _per90("key_passes"),
           "creates chances for teammates",
           "creates few chances"),
    Metric("shots", _per90("shots"),
           "shoots often",
           "rarely shoots"),
    Metric("xg", _per90("xg"),
           "produces a high expected-goals total per 90",
           None),
    Metric("pressures", _per90("pressures"),
           "presses opponents intensely without the ball",
           "does little pressing without the ball"),
    # These counts include unsuccessful attempts; do not describe them as wins.
    Metric("defensive_actions",
           lambda r: (r["tackles"] + r["interceptions"]) * 90 / float(r["minutes_played"]),
           "frequently attempts tackles and interceptions",
           "makes few tackles and interceptions"),
]

# Common names for each role, so queries like "number 6" or "centre-forward" match.
# Actions avoid the word "forward" so it only ever refers to a position.
ROLE_NAMES = {
    "Goalkeeper": "Goalkeeper",
    "Centre-back": "Centre-back (central defender)",
    "Full-back": "Full-back (wide defender or wing-back)",
    "Defensive midfielder": "Defensive midfielder (holding midfielder, number 6)",
    "Central midfielder": "Central midfielder (number 8)",
    "Attacking midfielder": "Attacking midfielder (number 10)",
    "Winger": "Winger (wide forward)",
    "Striker": "Striker (centre-forward, number 9)",
}

# Outfield attacking/defensive stats say nothing useful about a goalkeeper.
GOALKEEPER_METRICS = {"passes", "pass_accuracy", "progressive_passes"}


def percentile_rank(values: list[float], v: float) -> float:
    """Share of `values` below v, counting ties as half, on a 0-100 scale."""
    if not values:
        raise ValueError("Cannot rank a metric against an empty comparison group.")
    below = sum(x < v for x in values)
    equal = sum(x == v for x in values)
    return 100 * (below + 0.5 * equal) / len(values)


def describe(group: str, percentiles: dict[str, float]) -> str:
    role = group.lower()
    elite, strong, weak = [], [], []
    for m in METRICS:
        if m.name not in percentiles:
            continue
        p = percentiles[m.name]
        if p >= TOP_10:
            elite.append(m.high)
        elif p >= TOP_25:
            strong.append(m.high)
        elif p <= BOTTOM_25 and m.low:
            weak.append(m.low)

    lines = [f"{ROLE_NAMES.get(group, group)}. Playing style compared with other {role}s at the tournament."]
    if elite:
        lines.append(f"Standout (top 10% of {role}s): " + "; ".join(elite) + ".")
    if strong:
        lines.append("Above average (top 25%): " + "; ".join(strong) + ".")
    if weak:
        lines.append("Below average (bottom 25%): " + "; ".join(weak) + ".")
    if not (elite or strong or weak):
        lines.append(f"A balanced {role} without standout strengths or weaknesses.")
    return "\n".join(lines)


def build_profiles(rows: list[dict]) -> list[tuple[dict, str]]:
    """Return (row, profile_text) for every player eligible for a profile."""
    eligible = [
        r for r in rows
        if r["position_group"] and r["minutes_played"] is not None
        and math.isfinite(float(r["minutes_played"]))
        and float(r["minutes_played"]) >= MIN_MINUTES
    ]
    groups: dict[tuple, list[dict]] = {}
    for r in eligible:
        key = (r.get("competition_id"), r.get("season_id"), r["position_group"])
        groups.setdefault(key, []).append(r)

    profiles = []
    for (_, _, group), members in groups.items():
        metrics = [m for m in METRICS if group != "Goalkeeper" or m.name in GOALKEEPER_METRICS]
        values = {m.name: [m.value(r) for r in members] for m in metrics}
        for r in members:
            pct = {m.name: percentile_rank(values[m.name], m.value(r)) for m in metrics}
            profiles.append((r, describe(group, pct)))
    return profiles


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    response = _get_client().embeddings.create(
        model=EMBED_MODEL, dimensions=EMBED_DIM, input=texts,
    )
    # Use the response indices so vectors cannot silently attach to the wrong
    # players, and reject incomplete/invalid batches before replacing profiles.
    if sorted(item.index for item in response.data) != list(range(len(texts))):
        raise ValueError("Embedding response does not contain one vector per input.")
    embeddings = [item.embedding for item in sorted(response.data, key=lambda item: item.index)]
    for vector in embeddings:
        if len(vector) != EMBED_DIM or not all(math.isfinite(x) for x in vector) or not any(vector):
            raise ValueError("Embedding response contains an invalid vector.")
    return embeddings


def generate_profiles_and_embed(conn: psycopg.Connection, competition_id: int, season_id: int):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT * FROM player_tournament_stats
            WHERE competition_id = %s AND season_id = %s
            """,
            (competition_id, season_id),
        )
        rows = cur.fetchall()

    profiles = build_profiles(rows)
    print(f"  {len(profiles)} of {len(rows)} players have >= {MIN_MINUTES} minutes and get a profile.")

    embedded = []
    chunk_size = 100
    for i in tqdm(range(0, len(profiles), chunk_size)):
        chunk = profiles[i : i + chunk_size]
        embedded.extend(zip(chunk, embed_texts([text for _, text in chunk]), strict=True))

    # Explicitly keep replacement atomic even on an autocommit connection.
    with conn.transaction():
        with conn.cursor() as cur:
            # Remove ineligible/stale profiles only after all embeddings succeed.
            cur.execute(
                "DELETE FROM player_profiles WHERE competition_id = %s AND season_id = %s",
                (competition_id, season_id),
            )
            cur.executemany(
                """
                INSERT INTO player_profiles
                    (player_id, competition_id, season_id, profile_text, embedding)
                VALUES (%s, %s, %s, %s, %s::vector)
                """,
                [
                    (row["player_id"], competition_id, season_id, text, str(embedding))
                    for (row, text), embedding in embedded
                ],
            )
    conn.commit()
    print(f"  Embedded {len(embedded)} profiles.")
