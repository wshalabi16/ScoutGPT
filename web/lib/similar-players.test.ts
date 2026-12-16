import { afterAll, beforeAll, describe, expect, it } from "vitest";
import sql, { withScope } from "./db";
import { parseScope, type Scope, type Tournament } from "./scope";
import { CROSS_TOURNAMENT_NOTE, findSimilarPlayers, PlayerLookupError } from "./similar-players";
import { loadTournaments } from "./tournaments";

// Opt in with SCOUTGPT_TEST_DATABASE_URL. Needs WC 2018 and WC 2022 loaded. These use stored
// profile vectors (similarTo), so they make no OpenAI calls.
const withDb = process.env.SCOUTGPT_TEST_DATABASE_URL ? describe : describe.skip;

withDb("findSimilarPlayers across tournaments", () => {
  let tournaments: Tournament[];
  const scope = (key: string): Scope => parseScope(key, tournaments)!;
  const like = (name: string, referenceTournament: string | null = null, resultTournaments: string[] | null = null) =>
    ({ description: null, similarTo: name, referenceTournament, resultTournaments, positions: null, limit: 10 });

  beforeAll(async () => { tournaments = await loadTournaments(); });
  afterAll(() => sql.end());

  it("treats a player with several tournament profiles as one person and uses the latest", async () => {
    // Derived from the loaded data, so loading more tournaments does not break the test.
    const [{ latest, profiles }] = await withScope("all:male", (tx) => tx`
      SELECT (ARRAY_AGG(t.label ORDER BY t.last_match_date DESC))[1] AS latest, COUNT(*)::int AS profiles
      FROM player_profiles pp JOIN players p USING (player_id) JOIN tournaments t USING (competition_id, season_id)
      WHERE p.player_name = 'Luka Modrić'`);
    expect(profiles).toBeGreaterThan(1);
    const result = await findSimilarPlayers(like("Modric"), scope("all:male"));
    expect(result.reference).toMatchObject({ name: "Luka Modrić", tournament: latest, choice: "latest" });
  });

  it("returns each player once and never the reference player", async () => {
    const result = await findSimilarPlayers(like("Modric"), scope("all:male"));
    const names = result.players.map((p) => p.name);
    const mens = tournaments.filter((t) => t.gender === "male").map((t) => t.label);
    expect(new Set(names).size).toBe(names.length);
    expect(names).not.toContain("Luka Modrić");
    expect(result.players.every((p) => mens.includes(p.tournament))).toBe(true);
  });

  it("uses the requested tournament profile", async () => {
    const result = await findSimilarPlayers(like("Modric", "43:3"), scope("all:male"));
    expect(result.reference).toMatchObject({ tournament: "FIFA World Cup 2018", choice: "requested" });
  });

  it("compares a 2018 profile with players from 2022 only", async () => {
    const result = await findSimilarPlayers(like("Toni Kroos", "43:3", ["43:106"]), scope("all:male"));
    expect(result.reference).toMatchObject({ name: "Toni Kroos", tournament: "FIFA World Cup 2018" });
    expect(result.players.length).toBeGreaterThan(0);
    expect(result.players.every((p) => p.tournament === "FIFA World Cup 2022")).toBe(true);
    expect(result.note).toBe(CROSS_TOURNAMENT_NOTE);
  });

  it("normalizes whitespace in selected result tournaments", async () => {
    const result = await findSimilarPlayers(like("Toni Kroos", "43:3", [" 43:106 "]), scope("all:male"));
    expect(result.players.length).toBeGreaterThan(0);
    expect(result.players.every((p) => p.tournament === "FIFA World Cup 2022")).toBe(true);
  });

  it("stays inside a single-tournament scope", async () => {
    const result = await findSimilarPlayers(like("Modric"), scope("43:3"));
    expect(result.reference).toMatchObject({ tournament: "FIFA World Cup 2018", choice: "only" });
    expect(result.players.every((p) => p.tournament === "FIFA World Cup 2018")).toBe(true);
    expect(result.note).toBeNull();
  });

  it("resolves a football nickname to the canonical player", async () => {
    const result = await findSimilarPlayers(like("Pedri"), scope("55:282"));
    expect(result.reference?.name).toMatch(/Pedro Gonz/);
    expect(result.players.length).toBeGreaterThan(0);
  });

  it("explains when the requested tournament has no profile for the player", async () => {
    await expect(findSimilarPlayers(like("Modric", "43:106"), scope("43:3"))).rejects.toThrow(/no style profile for tournament 43:106/);
  });

  it("does not find players who only played outside the scope", async () => {
    await expect(findSimilarPlayers(like("Bellingham"), scope("43:3")))
      .rejects.toThrow(/No player matching "Bellingham" has a style profile in FIFA World Cup 2018/);
  });

  it("still reports genuinely different people with the same name as ambiguous", async () => {
    await expect(findSimilarPlayers(like("Silva"), scope("all:male"))).rejects.toThrow(PlayerLookupError);
    await expect(findSimilarPlayers(like("Silva"), scope("all:male"))).rejects.toThrow(/matches several players/);
  });
});
