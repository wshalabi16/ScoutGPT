import { openai } from "@ai-sdk/openai";
import { embed } from "ai";
import sql, { cancellableQuery, COMPETITION_ID, SEASON_ID } from "./db";

export const POSITION_GROUPS = [
  "Goalkeeper", "Centre-back", "Full-back", "Defensive midfielder",
  "Central midfielder", "Attacking midfielder", "Winger", "Striker",
] as const;

export const MAX_SIMILAR = 10;

export type SimilarPlayer = {
  name: string;
  team: string;
  position: string;
  minutes: number;
  similarity: number;
  profile: string;
};

export type SimilarPlayersResult = {
  mode: "description" | "player";
  query: string;
  reference: SimilarPlayer | null;
  positions: string[] | null;
  players: SimilarPlayer[];
  durationMs: number;
};

export class PlayerLookupError extends Error {}

const PLAYER_COLUMNS = sql`
  p.player_name AS name, t.team_name AS team, s.position_group AS position,
  ROUND(s.minutes_played)::int AS minutes, pp.profile_text AS profile
`;

const PROFILE_JOINS = sql`
  FROM player_profiles pp
  JOIN players p ON p.player_id = pp.player_id
  JOIN player_tournament_stats s
    ON s.player_id = pp.player_id
   AND s.competition_id = pp.competition_id AND s.season_id = pp.season_id
  JOIN teams t ON t.team_id = s.team_id
  WHERE pp.competition_id = ${COMPETITION_ID} AND pp.season_id = ${SEASON_ID}
`;

async function findReference(name: string, signal?: AbortSignal) {
  // Literal name fragment, accent-insensitive; LIKE wildcards in the input are escaped.
  const pattern = `%${name.replace(/[\\%_]/g, (c) => "\\" + c)}%`;
  const found = await cancellableQuery(sql<(Omit<SimilarPlayer, "similarity"> & { player_id: number; embedding: string })[]>`
    SELECT pp.player_id, pp.embedding::text AS embedding, ${PLAYER_COLUMNS}
    ${PROFILE_JOINS}
      AND unaccent(p.player_name) ILIKE unaccent(${pattern})
    ORDER BY lower(unaccent(p.player_name)) = lower(unaccent(${name})) DESC, p.player_name
    LIMIT 11
  `, signal);
  if (found.length === 0) {
    throw new PlayerLookupError(
      `No profiled player matches "${name}". Only players with at least 180 minutes at the 2018 World Cup have style profiles.`,
    );
  }
  const exact = found.filter((r) => r.name.localeCompare(name, undefined, { sensitivity: "base" }) === 0);
  const matches = exact.length ? exact : found;
  if (matches.length > 1) {
    throw new PlayerLookupError(
      `"${name}" matches several players: ${matches.slice(0, 10).map((r) => r.name).join(", ")}. Unless the conversation already makes clear which one is meant, ask the user rather than choosing.`,
    );
  }
  return matches[0];
}

export async function findSimilarPlayers(input: {
  description: string | null;
  similarTo: string | null;
  positions: string[] | null;
  limit: number | null;
}, signal?: AbortSignal): Promise<SimilarPlayersResult> {
  signal?.throwIfAborted();
  const started = Date.now();
  const description = input.description?.trim() || null;
  const similarTo = input.similarTo?.trim() || null;
  if (Boolean(description) === Boolean(similarTo)) {
    throw new PlayerLookupError("Provide exactly one of description or similarTo.");
  }
  const limit = Math.min(Math.max(Math.round(input.limit ?? 5), 1), MAX_SIMILAR);
  const positions = input.positions?.length ? [...new Set(input.positions)] : null;

  let vector: string;
  let excludeId = -1;
  let reference: SimilarPlayer | null = null;
  if (similarTo) {
    const ref = await findReference(similarTo, signal);
    vector = ref.embedding;
    excludeId = ref.player_id;
    reference = { name: ref.name, team: ref.team, position: ref.position, minutes: ref.minutes, similarity: 1, profile: ref.profile };
  } else {
    const { embedding } = await embed({
      model: openai.embeddingModel("text-embedding-3-small"),
      value: description!,
      abortSignal: signal,
    });
    vector = JSON.stringify(embedding);
  }

  const players = await cancellableQuery(sql<SimilarPlayer[]>`
    SELECT ${PLAYER_COLUMNS},
           ROUND((1 - (pp.embedding <=> ${vector}::vector))::numeric, 3)::float AS similarity
    ${PROFILE_JOINS}
      AND pp.player_id <> ${excludeId}
      ${positions ? sql`AND s.position_group IN ${sql(positions)}` : sql``}
    ORDER BY pp.embedding <=> ${vector}::vector, pp.player_id
    LIMIT ${limit}
  `, signal);

  return {
    mode: similarTo ? "player" : "description",
    query: (similarTo ?? description)!,
    reference,
    positions,
    players: [...players],
    durationMs: Date.now() - started,
  };
}
