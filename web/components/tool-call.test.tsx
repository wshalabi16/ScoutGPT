import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ToolCall, type ScoutToolPart } from "./tool-call";

describe("tool cards", () => {
  const pending: ScoutToolPart = {
    type: "tool-queryStats", toolCallId: "query-1", state: "input-available", input: { sql: "SELECT 1" },
  };

  it("marks unfinished calls as stopped when streaming has ended", () => {
    expect(renderToStaticMarkup(<ToolCall part={pending} />)).toContain("Stopped");
    expect(renderToStaticMarkup(<ToolCall part={pending} active />)).toContain("Running");
  });

  it("shows search timing and the profile in the result row", () => {
    const part: ScoutToolPart = {
      type: "tool-findSimilarPlayers", toolCallId: "search-1", state: "output-available",
      input: { description: "presses intensely", similarTo: null, referenceTournament: null, resultTournaments: null, positions: ["Striker"], limit: 5 },
      output: {
        mode: "description", query: "presses intensely", scope: "All men's tournaments", reference: null,
        positions: ["Striker"], note: null, durationMs: 123,
        players: [{
          name: "Player", team: "Team", position: "Striker", minutes: 250, tournament: "FIFA World Cup 2022",
          similarity: 0.6, profile: "Presses opponents intensely.",
        }],
      },
    };
    const html = renderToStaticMarkup(<ToolCall part={part} />);
    expect(html).toContain("123");
    expect(html).toContain("ms");
    expect(html).toContain('title="Presses opponents intensely."');
  });
});
