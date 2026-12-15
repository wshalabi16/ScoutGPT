import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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

import { POST } from "./route";

const messages = [{ id: "user-1", role: "user", parts: [{ type: "text", text: "Top scorers?" }] }];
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
  it.each([null, {}, { messages: [] }, { messages: [{ role: "system", parts: [] }] },
    { messages: [{ id: "bad", role: "user", parts: [{ type: "invented" }] }] },
    { messages: Array.from({ length: 101 }, () => messages[0]) },
  ])("rejects invalid conversation %j without contacting the model", async (body) => {
    expect((await POST(request(body))).status).toBe(400);
    expect(mocks.streamText).not.toHaveBeenCalled();
  });

  it("rejects malformed JSON", async () => {
    expect((await POST(new Request("http://localhost/api/chat", { method: "POST", body: "{" }))).status).toBe(400);
  });

  it("limits the conversation size", async () => {
    expect((await POST(request({ messages, padding: "x".repeat(1_000_000) }))).status).toBe(413);
  });

  it("reports a missing server key before attempting a model request", async () => {
    vi.stubEnv("OPENAI_API_KEY", "");
    expect((await POST(request({ messages }))).status).toBe(503);
    expect(mocks.streamText).not.toHaveBeenCalled();
  });

  it("forwards request cancellation", async () => {
    const req = request({ messages });
    expect((await POST(req)).status).toBe(200);
    expect(mocks.streamText).toHaveBeenCalledWith(expect.objectContaining({ abortSignal: req.signal }));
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
    expect((await POST(request({ messages: [...messages, stopped, followUp] }))).status).toBe(200);
    const modelMessages = await mocks.convertToModelMessages.mock.results.at(-1)!.value;
    expect(JSON.stringify(modelMessages)).not.toContain('"tool-call"');
  });
});
