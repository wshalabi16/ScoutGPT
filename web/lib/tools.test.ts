import { describe, expect, it } from "vitest";
import { parseScope, type Tournament } from "./scope";
import { makeTools } from "./tools";

const tournament = (key: string, label: string): Tournament => {
  const [competitionId, seasonId] = key.split(":").map(Number);
  return { key, competitionId, seasonId, label, gender: "male", matches: 64, firstMatchDate: "2022-11-20", lastMatchDate: "2022-12-18" };
};
const ready = [tournament("43:3", "FIFA World Cup 2018"), tournament("43:106", "FIFA World Cup 2022")];

function descriptions(scopeKey: string, hasEvents = true) {
  const tools = makeTools({ scope: parseScope(scopeKey, ready)!, tournaments: ready, stages: ["Final", "Group Stage"], hasEvents });
  return { sql: tools.queryStats.description!, similar: tools.findSimilarPlayers.description! };
}

describe("tool descriptions", () => {
  it("list only the tournaments in a single-tournament scope", () => {
    const { sql, similar } = descriptions("43:106");
    expect(sql).toContain("43:106: FIFA World Cup 2022");
    expect(sql).not.toContain("FIFA World Cup 2018");
    expect(similar).toContain("Searches FIFA World Cup 2022 only");
    expect(similar).not.toContain("43:3");
  });

  it("tell the model not to sum across tournaments under an all scope", () => {
    const { sql, similar } = descriptions("all:male");
    expect(sql).toContain("43:3: FIFA World Cup 2018");
    expect(sql).toContain("43:106: FIFA World Cup 2022");
    expect(sql).toMatch(/never add stats up\s+across tournaments/);
    expect(similar).toMatch(/not the same absolute level/);
  });

  it("are strict, so the model cannot omit nullable inputs", () => {
    // Without strict mode the model sometimes left out `description` and the call failed validation.
    const tools = makeTools({ scope: parseScope("all:male", ready)!, tournaments: ready, stages: [], hasEvents: true });
    expect(tools.queryStats.strict).toBe(true);
    expect(tools.findSimilarPlayers.strict).toBe(true);
  });

  it("use stage values from the data", () => {
    expect(descriptions("43:106").sql).toContain("'Final', 'Group Stage'");
  });

  it("reject tournament keys outside the scope before touching the database", async () => {
    const tools = makeTools({ scope: parseScope("43:106", ready)!, tournaments: ready, stages: [], hasEvents: true });
    const input = {
      description: null, similarTo: "Toni Kroos", referenceTournament: "43:3",
      resultTournaments: null, positions: null, limit: 5,
    };
    await expect(tools.findSimilarPlayers.execute!(input, { toolCallId: "t", messages: [] } as never))
      .rejects.toThrow(/Not a tournament key in this scope: 43:3/);
  });

  it("only offer the events table when it exists", () => {
    expect(descriptions("43:106", true).sql).toContain("- events:");
    expect(descriptions("43:106", false).sql).not.toContain("- events:");
  });
});
