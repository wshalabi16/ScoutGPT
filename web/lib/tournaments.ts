import sql, { withScope } from "./db";
import type { Gender, Tournament } from "./scope";

/** Tournaments whose load finished every stage. Read per request so new loads appear without a restart. */
export async function loadTournaments(): Promise<Tournament[]> {
  const rows = await sql<{
    competition_id: number; season_id: number; label: string; gender: Gender;
    matches: number; first_match_date: string; last_match_date: string;
  }[]>`
    SELECT competition_id, season_id, label, gender, matches,
           first_match_date::text AS first_match_date, last_match_date::text AS last_match_date
    FROM tournaments
    ORDER BY gender, last_match_date DESC
  `;
  return rows.map((r) => ({
    key: `${r.competition_id}:${r.season_id}`,
    competitionId: r.competition_id,
    seasonId: r.season_id,
    label: r.label,
    gender: r.gender,
    matches: r.matches,
    firstMatchDate: r.first_match_date,
    lastMatchDate: r.last_match_date,
  }));
}

/** Match stages present in the scope, so the SQL tool description never lists stale values. */
export async function loadStages(scope: string): Promise<string[]> {
  const rows = await withScope(scope, (tx) => tx<{ stage: string }[]>`
    SELECT DISTINCT stage FROM matches WHERE stage <> '' ORDER BY stage
  `);
  return rows.map((r) => r.stage);
}

/** A deployment may ship only derived tables; the tool description must then not offer raw events. */
export async function hasEventsTable(): Promise<boolean> {
  const [row] = await sql<{ present: boolean }[]>`SELECT to_regclass('public.events') IS NOT NULL AS present`;
  return row.present;
}
