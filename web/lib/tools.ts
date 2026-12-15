import { tool } from "ai";
import { z } from "zod";
import { findSimilarPlayers, MAX_SIMILAR, POSITION_GROUPS } from "./similar-players";
import { MAX_ROWS, runStatsQuery } from "./stats-query";

const SCHEMA = `
Dataset: StatsBomb open data, FIFA World Cup 2018 only (competition_id 43, season_id 3): 64 matches, 32 national teams, 604 players.

Tables:
- player_tournament_stats: ONE ROW PER PLAYER for the whole tournament. Prefer this table.
  player_id, team_id, matches_played, minutes_played (real playing time incl. stoppage, excl. penalty shootouts),
  shots, shots_on_target, goals (excl. shootout penalties and own goals), xg (StatsBomb expected goals, excl. shootouts),
  passes_attempted, passes_completed, key_passes (passes leading directly to a shot),
  dribbles_attempted, dribbles_completed, pressures, tackles (tackle attempts, incl. unsuccessful), interceptions,
  progressive_passes (completed open-play passes), progressive_carries: the ball ends at least 30 m closer to goal within
  the own half, 15 m across halves, or 10 m within the opponent's half,
  primary_position (StatsBomb name, e.g. 'Left Center Back'),
  position_group (one of: ${POSITION_GROUPS.join(", ")}).
- player_match_stats: one row per player per match: player_id, match_id, team_id, minutes_played and the same counting stats (no position columns).
- players: player_id, player_name (full names with accents, e.g. 'Lionel Andrés Messi Cuccittini', 'Luka Modrić'). nickname and country are always NULL; use teams for nationality.
- teams: team_id, team_name (national teams, e.g. 'France', 'South Korea').
- matches: match_id, match_date, home_team_id, away_team_id, home_score, away_score (excl. shootouts),
  stage ('Group Stage', 'Round of 16', 'Quarter-finals', 'Semi-finals', '3rd Place Final', 'Final').
- events: raw StatsBomb events (227k rows). Use only when the stats tables cannot answer, and always filter by match_id or player_id.
  match_id, period (5 = penalty shootout), minute, type (e.g. 'Pass', 'Shot', 'Own Goal For'), player_id, team_id,
  location_x, location_y (120x80 pitch, attacking toward x = 120), extra JSONB (e.g. extra->>'shot_outcome').

Rules:
- Find players by name with unaccent(p.player_name) ILIKE unaccent('%surname%').
- Per 90: stat * 90.0 / NULLIF(minutes_played, 0). When ranking per-90 or percentage stats, require a sample
  (e.g. minutes_played >= 180, passes_attempted >= 50 for pass accuracy) and state the threshold in your answer.
- Pass completion % = 100.0 * passes_completed / NULLIF(passes_attempted, 0). Round with ROUND(x::numeric, 2).
- Filter the eight broad roles using position_group, e.g. position_group = 'Centre-back'.
  primary_position contains raw StatsBomb labels such as 'Left Center Back', not the broad role names.
- Return names (join players/teams), not just IDs. Never select player_profiles.embedding.
`.trim();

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

export const tools = {
  queryStats: tool({
    description: `Run ONE read-only PostgreSQL SELECT for exact numbers, rankings, comparisons and filters. At most ${MAX_ROWS} rows are returned.\n\n${SCHEMA}`,
    inputSchema: z.object({
      sql: z.string().describe("A single SELECT (or WITH ... SELECT) statement. No semicolons or comments."),
    }),
    execute: ({ sql }, { abortSignal }) => runStatsQuery(sql, abortSignal),
  }),

  findSimilarPlayers: tool({
    description: `Find players by playing STYLE using vector similarity over text profiles. Use for "players like X" and style requests ("a ball-playing centre-back"). It returns a style shortlist, not a ranking: use queryStats for exact numbers.

Profiles exist only for players with at least 180 minutes. Each profile ranks the player's per-90 stats against the same position group, using only these phrases (high / low):
${PROFILE_PHRASES.map((p) => `- ${p}`).join("\n")}

Give EITHER similarTo OR description, and set the other to null.
Do not pass the user's shorthand as the description: rewrite it with the phrases above, and set positions whenever a role is implied.
Example: "high-pressing forward" -> description "presses opponents intensely without the ball", positions ["Striker", "Winger"].`,
    inputSchema: z.object({
      description: z.string().nullable().describe("Style description written with the profile phrases, or null."),
      similarTo: z.string().nullable().describe("Name of a player to find similar players to, or null."),
      positions: z.array(z.enum(POSITION_GROUPS)).nullable().describe("Restrict to these position groups, or null for any."),
      limit: z.number().int().nullable().describe(`Number of players to return, 1-${MAX_SIMILAR}. Null for 5.`),
    }),
    execute: (input, { abortSignal }) => findSimilarPlayers(input, abortSignal),
  }),
};
