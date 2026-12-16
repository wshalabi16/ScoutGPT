import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Tournament } from "@/lib/scope";

const mocks = vi.hoisted(() => ({ streamText: vi.fn(), convertToModelMessages: vi.fn() }));
vi.mock("@/lib/env", () => ({}));
vi.mock("@ai-sdk/openai", () => ({ openai: vi.fn(() => "test-model") }));
vi.mock("ai", async (importOriginal) => {
  const actual = await importOriginal<typeof import("ai")>();
  mocks.convertToModelMessages.mockImplementation(actual.convertToModelMessages);
  return {
    ...actual,
    streamText: mocks.streamText,
    convertToModelMessages: mocks.convertToModelMessages,
    toUIMessageStream: () => new ReadableStream({ start(controller) { controller.close(); } }),
  };
});

const READY: Tournament[] = [
  { key: "43:3", competitionId: 43, seasonId: 3, label: "FIFA World Cup 2018", gender: "male",
    matches: 64, firstMatchDate: "2018-06-14", lastMatchDate: "2018-07-15" },
  { key: "43:106", competitionId: 43, seasonId: 106, label: "FIFA World Cup 2022", gender: "male",
    matches: 64, firstMatchDate: "2022-11-20", lastMatchDate: "2022-12-18" },
];
vi.mock("@/lib/tournaments", () => ({
  loadTournaments: vi.fn(async () => READY),
  loadStages: vi.fn(async () => ["Group Stage", "Final"]),
  hasEventsTable: vi.fn(async () => true),
}));

import { POST } from "./route";
import { hasEventsTable, loadStages, loadTournaments } from "@/lib/tournaments";

const messages = [{ id: "user-1", role: "user", parts: [{ type: "text", text: "Top scorers?" }] }];
const scope = "43:106";
function request(body: unknown) {
  return new Request("http://localhost/api/chat", { method: "POST", body: JSON.stringify(body) });
}

beforeEach(() => {
  vi.stubEnv("OPENAI_API_KEY", "test-key");
  mocks.streamText.mockReturnValue({ stream: {} });
});
afterEach(() => {
  vi.clearAllMocks();
  vi.unstubAllEnvs();
});

describe("POST /api/chat", () => {
  it.each([null, {}, { messages: [], scope }, { messages: [{ role: "system", parts: [] }], scope },
    { messages: [{ id: "bad", role: "user", parts: [{ type: "invented" }] }], scope },
    { messages: Array.from({ length: 101 }, () => messages[0]), scope },
  ])("rejects invalid conversation %j without contacting the model", async (body) => {
    expect((await POST(request(body))).status).toBe(400);
    expect(mocks.streamText).not.toHaveBeenCalled();
  });

  it.each([
    ["missing", undefined],
    ["unknown tournament", "99:99"],
    ["malformed", "all"],
    ["gender with nothing loaded", "all:female"],
  ])("rejects a %s scope without contacting the model", async (_, badScope) => {
    const response = await POST(request({ messages, scope: badScope }));
    expect(response.status).toBe(400);
    expect((await response.json()).error).toMatch(/Choose a tournament/);
    expect(mocks.streamText).not.toHaveBeenCalled();
  });

  it("scopes the instructions to the selected tournament", async () => {
    expect((await POST(request({ messages, scope }))).status).toBe(200);
    const { instructions } = mocks.streamText.mock.calls[0][0];
    expect(instructions).toContain("This conversation is limited to: FIFA World Cup 2022");
    expect(instructions).toContain("Loaded data: these complete international tournaments: FIFA World Cup 2018; FIFA World Cup 2022");
  });

  it("rejects malformed JSON", async () => {
    expect((await POST(new Request("http://localhost/api/chat", { method: "POST", body: "{" }))).status).toBe(400);
  });

  it("limits the conversation size", async () => {
    expect((await POST(request({ messages, scope, padding: "x".repeat(1_000_000) }))).status).toBe(413);
  });

  it("reports a missing server key before attempting a model request", async () => {
    vi.stubEnv("OPENAI_API_KEY", "");
    expect((await POST(request({ messages, scope }))).status).toBe(503);
    expect(mocks.streamText).not.toHaveBeenCalled();
  });

  it.each(["catalog", "stages", "events"])("returns a clear 503 when loading %s fails", async (step) => {
    const lookup = step === "catalog" ? loadTournaments : step === "stages" ? loadStages : hasEventsTable;
    vi.mocked(lookup).mockRejectedValueOnce(new Error("connection refused"));
    const response = await POST(request({ messages, scope }));
    expect(response.status).toBe(503);
    expect((await response.json()).error).toContain("database is unavailable");
    expect(mocks.streamText).not.toHaveBeenCalled();
  });

  it("forwards request cancellation", async () => {
    const req = request({ messages, scope });
    expect((await POST(req)).status).toBe(200);
    expect(mocks.streamText).toHaveBeenCalledWith(expect.objectContaining({ abortSignal: req.signal }));
    expect(mocks.streamText).toHaveBeenCalledWith(expect.objectContaining({
      temperature: 0, providerOptions: { openai: { reasoningEffort: "none" } },
    }));
    expect(mocks.convertToModelMessages).toHaveBeenCalledWith(messages,
      expect.objectContaining({ ignoreIncompleteToolCalls: true }));
  });

  it.each(["input-streaming", "input-available"])("resumes after Stop during %s", async (state) => {
    const stopped = {
      id: "assistant-1", role: "assistant", parts: [{
        type: "tool-queryStats", toolCallId: "query-1", state,
        input: state === "input-streaming" ? { sql: "SELECT" } : { sql: "SELECT 1" },
      }],
    };
    const followUp = { id: "user-2", role: "user", parts: [{ type: "text", text: "Who scored most?" }] };
    expect((await POST(request({ messages: [...messages, stopped, followUp], scope }))).status).toBe(200);
    const modelMessages = await mocks.convertToModelMessages.mock.results.at(-1)!.value;
    expect(JSON.stringify(modelMessages)).not.toContain('"tool-call"');
  });
});
