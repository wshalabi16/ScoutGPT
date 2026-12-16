import { openai } from "@ai-sdk/openai";
import { embed } from "ai";
import type postgres from "postgres";
import { cancellableQuery, withScope } from "./db";
import type { Scope } from "./scope";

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
  tournament: string;
  similarity: number;
  profile: string;
};

/** How the reference player's profile was picked: asked for, their only one in scope, or their most recent. */
export type ReferenceChoice = "requested" | "only" | "latest";

export type SimilarPlayersResult = {
  mode: "description" | "player";
  query: string;
  scope: string;
  reference: (Omit<SimilarPlayer, "similarity"> & { choice: ReferenceChoice }) | null;
  positions: string[] | null;
  players: SimilarPlayer[];
  /** Set when results come from other tournaments than the reference profile; the model should pass it on. */
  note: string | null;
  durationMs: number;
};

export const CROSS_TOURNAMENT_NOTE =
  "Profiles rank players against their own tournament's peers, so these matches have a similar style relative to " +
  "their tournament, not the same level, and say nothing about improvement or decline. Tell the user this.";

export class PlayerLookupError extends Error {}

type Tx = postgres.TransactionSql;

// Row-level security already limits player_profiles and player_tournament_stats to the scope,
// so none of these queries filter by tournament themselves.
const columns = (tx: Tx) => tx`
  p.player_name AS name, t.team_name AS team, s.position_group AS position,
  ROUND(s.minutes_played)::int AS minutes, tr.label AS tournament, pp.profile_text AS profile
`;

const joins = (tx: Tx) => tx`
  FROM player_profiles pp
  JOIN players p ON p.player_id = pp.player_id
  JOIN player_tournament_stats s
    ON s.player_id = pp.player_id
   AND s.competition_id = pp.competition_id AND s.season_id = pp.season_id
  JOIN teams t ON t.team_id = s.team_id
  JOIN tournaments tr ON tr.competition_id = pp.competition_id AND tr.season_id = pp.season_id
`;

/** Resolves a name to one person who has a profile in scope. Ambiguity is only across different people. */
async function findPerson(tx: Tx, name: string, scope: Scope, signal?: AbortSignal) {
  // Literal name fragment, accent-insensitive; LIKE wildcards in the input are escaped.
  const pattern = `%${name.replace(/[\\%_]/g, (c) => "\\" + c)}%`;
  const people = await cancellableQuery(tx<{ player_id: number; name: string; nickname: string | null }[]>`
    SELECT p.player_id, p.player_name AS name, p.nickname
    FROM players p
    WHERE (unaccent(p.player_name) ILIKE unaccent(${pattern})
           OR unaccent(COALESCE(p.nickname, '')) ILIKE unaccent(${pattern}))
      AND EXISTS (SELECT 1 FROM player_profiles pp WHERE pp.player_id = p.player_id)
    ORDER BY (lower(unaccent(p.player_name)) = lower(unaccent(${name}))
              OR lower(unaccent(COALESCE(p.nickname, ''))) = lower(unaccent(${name}))) DESC, p.player_name
    LIMIT 11
  `, signal);
  if (people.length === 0) {
    throw new PlayerLookupError(
      `No player matching "${name}" has a style profile in ${scope.label}. Profiles need at least 180 minutes in a tournament.`,
    );
  }
  const exact = people.filter((r) => [r.name, r.nickname].some((alias) =>
    alias?.localeCompare(name, undefined, { sensitivity: "base" }) === 0));
  const matches = exact.length ? exact : people;
  if (matches.length > 1) {
    throw new PlayerLookupError(
      `"${name}" matches several players: ${matches.slice(0, 10).map((r) => r.name).join(", ")}. Unless the conversation already makes clear which one is meant, ask the user rather than choosing.`,
    );
  }
  return matches[0];
}

async function chooseProfile(
  tx: Tx, person: { player_id: number; name: string }, referenceTournament: string | null, signal?: AbortSignal,
) {
  const profiles = await cancellableQuery(tx<(Omit<SimilarPlayer, "similarity"> & { key: string; embedding: string })[]>`
    SELECT pp.competition_id || ':' || pp.season_id AS key, pp.embedding::text AS embedding, ${columns(tx)}
    ${joins(tx)}
    WHERE pp.player_id = ${person.player_id}
    ORDER BY tr.last_match_date DESC, pp.competition_id DESC, pp.season_id DESC
  `, signal);
  if (profiles.length === 0) {
    throw new PlayerLookupError(`${person.name} has no style profile currently available in this scope. Reload the tournament list and try again.`);
  }
  if (referenceTournament) {
    const requested = profiles.find((p) => p.key === referenceTournament);
    if (!requested) {
      throw new PlayerLookupError(
        `${person.name} has no style profile for tournament ${referenceTournament} in this scope. Profiles available: ${profiles.map((p) => `${p.tournament} (${p.key})`).join(", ")}.`,
      );
    }
    return { profile: requested, choice: "requested" as const };
  }
  return { profile: profiles[0], choice: profiles.length > 1 ? ("latest" as const) : ("only" as const) };
}

export async function findSimilarPlayers(input: {
  description: string | null;
  similarTo: string | null;
  referenceTournament: string | null;
  resultTournaments: string[] | null; // keys already checked to be in scope
  positions: string[] | null;
  limit: number | null;
}, scope: Scope, signal?: AbortSignal): Promise<SimilarPlayersResult> {
  signal?.throwIfAborted();
  const started = Date.now();
  const description = input.description?.trim() || null;
  const similarTo = input.similarTo?.trim() || null;
  const referenceTournament = input.referenceTournament?.trim() || null;
  if (Boolean(description) === Boolean(similarTo)) {
    throw new PlayerLookupError("Provide exactly one of description or similarTo.");
  }
  if (referenceTournament && !similarTo) {
    throw new PlayerLookupError("referenceTournament only applies together with similarTo.");
  }
  const limit = Math.min(Math.max(Math.round(input.limit ?? 5), 1), MAX_SIMILAR);
  const positions = input.positions?.length ? [...new Set(input.positions)] : null;
  const resultTournaments = input.resultTournaments?.length ? [...new Set(input.resultTournaments.map((key) => key.trim()))] : null;

  // Embed before opening the transaction, so no pooled connection waits on OpenAI.
  const described = description
    ? JSON.stringify((await embed({
        model: openai.embeddingModel("text-embedding-3-small"),
        value: description,
        abortSignal: signal,
      })).embedding)
    : null;

  const { reference, players } = await withScope(scope.key, async (tx) => {
    let vector = described;
    let excludeId = -1;
    let reference: SimilarPlayersResult["reference"] = null;
    if (similarTo) {
      const person = await findPerson(tx, similarTo, scope, signal);
      const { profile, choice } = await chooseProfile(tx, person, referenceTournament, signal);
      vector = profile.embedding;
      excludeId = person.player_id;
      reference = {
        name: profile.name, team: profile.team, position: profile.position, minutes: profile.minutes,
        tournament: profile.tournament, profile: profile.profile, choice,
      };
    }

    // Each player once: their closest profile in scope, then the closest players overall.
    const rows = await cancellableQuery(tx<SimilarPlayer[]>`
      SELECT name, team, position, minutes, tournament, profile, similarity FROM (
        SELECT DISTINCT ON (pp.player_id) pp.player_id, ${columns(tx)},
               1 - (pp.embedding <=> ${vector}::vector) AS similarity
        ${joins(tx)}
        WHERE pp.player_id <> ${excludeId}
          ${positions ? tx`AND s.position_group IN ${tx(positions)}` : tx``}
          ${resultTournaments ? tx`AND (pp.competition_id || ':' || pp.season_id) IN ${tx(resultTournaments)}` : tx``}
        ORDER BY pp.player_id, pp.embedding <=> ${vector}::vector,
                 tr.last_match_date DESC, pp.competition_id DESC, pp.season_id DESC
      ) best
      ORDER BY similarity DESC, player_id
      LIMIT ${limit}
    `, signal);
    return { reference, players: rows };
  });

  return {
    mode: similarTo ? "player" : "description",
    query: (similarTo ?? description)!,
    scope: scope.label,
    reference,
    positions,
    players: players.map((p) => ({ ...p, similarity: Math.round(p.similarity * 1000) / 1000 })),
    note: reference && players.some((p) => p.tournament !== reference.tournament) ? CROSS_TOURNAMENT_NOTE : null,
    durationMs: Date.now() - started,
  };
}
