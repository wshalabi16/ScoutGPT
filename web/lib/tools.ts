import { tool } from "ai";
import { z } from "zod";
import { tournamentsInScope, type Scope, type Tournament } from "./scope";
import { findSimilarPlayers, MAX_SIMILAR, PlayerLookupError, POSITION_GROUPS } from "./similar-players";
import { MAX_ROWS, runStatsQuery } from "./stats-query";

export type ToolContext = {
  scope: Scope;
  tournaments: Tournament[]; // all ready tournaments
  stages: string[];          // match stages present in the scope
  hasEvents: boolean;
};

function describeTournaments(list: Tournament[]) {
  return list
    .map((t) => `- ${t.key}: ${t.label} (${t.matches} matches, ${t.firstMatchDate} to ${t.lastMatchDate})`)
    .join("\n");
}

function schemaDescription({ scope, tournaments, stages, hasEvents }: ToolContext) {
  const inScope = tournamentsInScope(scope, tournaments);
  const scopeRules = scope.kind === "tournament"
    ? `The database returns only rows from ${scope.label}, so every table below is already limited to it.`
    : `The database returns only rows from these ${inScope.length} tournaments. player_tournament_stats has one row per player PER TOURNAMENT:
  label or group results by tournament (join tournaments on competition_id and season_id), and never add stats up
  across tournaments unless the user explicitly asks for combined totals.`;

  return `
Scope: ${scope.label}. ${scopeRules}
Tournaments in scope (key = competition_id:season_id):
${describeTournaments(inScope)}

Tables:
- player_tournament_stats: one row per player per tournament. Prefer this table.
  player_id, competition_id, season_id, team_id, matches_played, minutes_played (real playing time incl. stoppage, excl. penalty shootouts),
  shots, shots_on_target, goals (excl. shootout penalties and own goals), xg (StatsBomb expected goals, excl. shootouts),
  passes_attempted, passes_completed, key_passes (passes leading directly to a shot),
  dribbles_attempted, dribbles_completed, pressures, tackles (tackle attempts, incl. unsuccessful), interceptions,
  progressive_passes (completed open-play passes), progressive_carries: the ball ends at least 30 m closer to goal within
  the own half, 15 m across halves, or 10 m within the opponent's half,
  primary_position (StatsBomb name, e.g. 'Left Center Back'),
  position_group (one of: ${POSITION_GROUPS.join(", ")}).
- player_match_stats: one row per player per match: player_id, match_id, team_id, minutes_played and the same counting stats (no position columns).
  These are event/appearance records, not squad lists. A zero-minute row may be a bench booking; neither it nor an absent row establishes injury, unavailability or a missed match.
- tournaments: competition_id, season_id, label (e.g. 'FIFA World Cup 2022'), gender, matches, first_match_date, last_match_date.
- players: player_id, player_name (full names with accents), nickname (football name when supplied, e.g. 'Pedri', 'Rodri').
  country is NULL; use teams for the national team.
- teams: team_id, team_name (national teams as StatsBomb names them). Women's teams carry a suffix or prefix
  ('England Women''s', 'Scotland W', 'WNT Finland'), and some use official names: 'Côte d''Ivoire' (Ivory Coast),
  'Congo DR', 'Korea Republic', 'China PR', 'Czech Republic', 'Turkey', 'Cape Verde Islands'.
- matches: match_id, competition_id, season_id, match_date, home_team_id, away_team_id, home_score, away_score (excl. shootouts),
  stage (values in scope: ${stages.map((s) => `'${s}'`).join(", ")}).${hasEvents ? `
- events: raw StatsBomb events. Use only when the stats tables cannot answer, and always filter by match_id or player_id.
  match_id, period (5 = penalty shootout), minute, type (e.g. 'Pass', 'Shot', 'Own Goal For'), player_id, team_id,
  location_x, location_y (120x80 pitch, attacking toward x = 120), extra JSONB (e.g. extra->>'shot_outcome').` : ""}

Rules:
- Find players using (unaccent(p.player_name) ILIKE unaccent('%name%') OR unaccent(COALESCE(p.nickname, '')) ILIKE unaccent('%name%')).
  Match teams the same way with a
  distinctive part of the name (unaccent(t.team_name) ILIKE unaccent('%ivoire%')). Never compare team names with =.
  Escape a quote inside a string literal by doubling it ('Côte d''Ivoire').
- If a name lookup returns no rows, list the names in scope (e.g. SELECT team_name FROM teams) and retry before
  telling the user it is not in the data.
- Per 90: stat * 90.0 / NULLIF(minutes_played, 0). When ranking per-90 or percentage stats, require a sample
  (e.g. minutes_played >= 180, passes_attempted >= 50 for pass accuracy) and state the threshold in your answer.
- Pass completion % = 100.0 * passes_completed / NULLIF(passes_attempted, 0). Round with ROUND(x::numeric, 2).
- Goals in a match, by a team or in a tournament: sum matches.home_score / away_score. Do not count goals from events,
  which also contain penalty shootouts (period 5) and are much slower.
- Filter the eight broad roles using position_group, e.g. position_group = 'Centre-back'.
  primary_position contains raw StatsBomb labels such as 'Left Center Back', not the broad role names.
- Return names (join players/teams), not just IDs. Never select player_profiles.embedding.
- Use reporting aggregates, math, text and JSON functions. Functions that execute SQL strings are unavailable.
`.trim();
}

// Keep in sync with METRICS in ingest/embeddings.py: profiles are written in exactly these phrases.
const PROFILE_PHRASES = [
  "very involved in build-up with a high passing volume / rarely involved in build-up play",
  "completes a high proportion of passes / has a low pass completion rate",
  "progresses the ball upfield with passes / rarely plays passes that move the ball upfield",
  "carries the ball upfield into advanced areas / rarely carries the ball upfield",
  "beats opponents one-on-one with dribbles",
  "creates chances for teammates / creates few chances",
  "shoots often / rarely shoots",
  "produces a high expected-goals total per 90",
  "presses opponents intensely without the ball / does little pressing without the ball",
  "frequently attempts tackles and interceptions / makes few tackles and interceptions",
];

export function makeTools(context: ToolContext) {
  const { scope, tournaments } = context;
  const inScope = tournamentsInScope(scope, tournaments);

  // strict: OpenAI guarantees inputs match the schema (every field present, nullable when
  // optional). The SDK leaves it off by default, and the model then sometimes omits fields.
  return {
    queryStats: tool({
      strict: true,
      description: `Run ONE read-only PostgreSQL SELECT for exact numbers, rankings, comparisons and filters. At most ${MAX_ROWS} rows are returned.\n\n${schemaDescription(context)}`,
      inputSchema: z.object({
        sql: z.string().describe("A single SELECT (or WITH ... SELECT) statement. No semicolons or comments."),
      }),
      execute: ({ sql }, { abortSignal }) => runStatsQuery(sql, scope.key, abortSignal),
    }),

    findSimilarPlayers: tool({
      strict: true,
      description: `Find players by playing STYLE using vector similarity over text profiles. Use for "players like X" and style requests ("a ball-playing centre-back"). It returns a style shortlist, not a ranking: use queryStats for exact numbers.

Searches ${scope.label} only. Profiles exist for players with at least 180 minutes in a tournament. Each profile ranks the player's per-90 stats against the same position group IN THE SAME TOURNAMENT, using only these phrases (high / low):
${PROFILE_PHRASES.map((p) => `- ${p}`).join("\n")}

Because profiles are relative to each tournament's own players, a match across tournaments means a similar style relative to their peers, not the same absolute level, and not improvement or decline over time. Say so when comparing across tournaments.

Give EITHER similarTo OR description, and set the other to null.
Do not pass the user's shorthand as the description: rewrite it with the phrases above, and set positions whenever a role is implied.
Example: "high-pressing forward" -> description "presses opponents intensely without the ball", positions ["Striker", "Winger"].
A player can have profiles in several tournaments. With similarTo, set referenceTournament to a key below to choose which; otherwise
their only profile in scope, or their most recent one, is used. The result reports which; tell the user.
Results list each player once, labelled with the tournament of their closest profile.${scope.kind === "all" ? `
Set resultTournaments to limit results to some tournaments, e.g. "players at <tournament B> like X at <tournament A>"
-> similarTo X, referenceTournament <key of A>, resultTournaments [<key of B>].` : ""}
Tournament keys in scope:
${describeTournaments(inScope)}`,
      inputSchema: z.object({
        description: z.string().nullable().describe("Style description written with the profile phrases, or null."),
        similarTo: z.string().nullable().describe("Name of a player to find similar players to, or null."),
        referenceTournament: z.string().nullable().describe("Tournament key (competition_id:season_id) of the similarTo player's profile, or null."),
        resultTournaments: z.array(z.string()).nullable().describe("Only return players from these tournament keys, or null for the whole scope."),
        positions: z.array(z.enum(POSITION_GROUPS)).nullable().describe("Restrict to these position groups, or null for any."),
        limit: z.number().int().nullable().describe(`Number of players to return, 1-${MAX_SIMILAR}. Null for 5.`),
      }),
      execute: async (input, { abortSignal }) => {
        const keys = inScope.map((t) => t.key);
        const unknown = [input.referenceTournament, ...(input.resultTournaments ?? [])]
          .filter((key): key is string => Boolean(key) && !keys.includes(key!.trim()));
        if (unknown.length) {
          throw new PlayerLookupError(`Not a tournament key in this scope: ${unknown.join(", ")}. Keys in scope: ${keys.join(", ")}.`);
        }
        return findSimilarPlayers(input, scope, abortSignal);
      },
    }),
  };
}

export type ScoutTools = ReturnType<typeof makeTools>;
