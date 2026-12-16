// Shared by the browser (tournament picker) and the server (request validation).

export type Gender = "male" | "female";

export type Tournament = {
  key: string; // "<competition_id>:<season_id>", the value set as scoutgpt.scope
  competitionId: number;
  seasonId: number;
  label: string;
  gender: Gender;
  matches: number;
  firstMatchDate: string;
  lastMatchDate: string;
};

export type Scope =
  | { kind: "all"; key: `all:${Gender}`; gender: Gender; label: string }
  | { kind: "tournament"; key: string; gender: Gender; label: string; tournament: Tournament };

export const ALL_LABELS: Record<Gender, string> = {
  male: "All men's tournaments",
  female: "All women's tournaments",
};

/** Validates a picker value against the tournaments that are ready. Returns null if invalid. */
export function parseScope(value: unknown, tournaments: Tournament[]): Scope | null {
  if (value === "all:male" || value === "all:female") {
    const gender = value.slice(4) as Gender;
    if (!tournaments.some((t) => t.gender === gender)) return null;
    return { kind: "all", key: value, gender, label: ALL_LABELS[gender] };
  }
  const tournament = tournaments.find((t) => t.key === value);
  return tournament
    ? { kind: "tournament", key: tournament.key, gender: tournament.gender, label: tournament.label, tournament }
    : null;
}

export function tournamentsInScope(scope: Scope, tournaments: Tournament[]): Tournament[] {
  return scope.kind === "all"
    ? tournaments.filter((t) => t.gender === scope.gender)
    : [scope.tournament];
}

/** The scope a new visitor starts in: all men's tournaments if any are loaded. */
export function defaultScopeKey(tournaments: Tournament[]): string | null {
  if (tournaments.some((t) => t.gender === "male")) return "all:male";
  if (tournaments.some((t) => t.gender === "female")) return "all:female";
  return null;
}
