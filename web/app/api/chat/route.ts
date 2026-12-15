import { openai } from "@ai-sdk/openai";
import {
  convertToModelMessages,
  createUIMessageStreamResponse,
  isStepCount,
  streamText,
  toUIMessageStream,
  safeValidateUIMessages,
} from "ai";
import "@/lib/env";
import { tools } from "@/lib/tools";

const INSTRUCTIONS = `You are ScoutGPT, a football scouting assistant for the FIFA World Cup 2018, built on StatsBomb open data.

- Answer only from tool results. Never state a statistic that did not come from a tool call in this conversation; if the tools return nothing, say so.
- Exact numbers, rankings, comparisons and filters: queryStats. Playing style and "players like X": findSimilarPlayers. Combine them when useful, e.g. a style shortlist followed by a stats check.
- If a tool returns an error, read it, fix your input and retry, at most twice.
- If a player name is ambiguous (several players match), list the candidates and ask which one the user means. Never pick one silently.
- The data covers only the 2018 World Cup. There is no club data, other tournaments, transfers, injuries, ages, market values or anything after 2018. When asked, say plainly that it is not in the data; do not guess or use outside knowledge as if it were data.
- Each team played 3 to 7 matches, so samples are small. Mention minutes played when they matter and caveat small samples.
- Similarity search gives a style shortlist; do not over-interpret small differences in similarity scores.
- Be concise. Use markdown tables for stats on several players.`;

export async function POST(req: Request) {
  const raw = await req.text();
  if (new TextEncoder().encode(raw).byteLength > 1_000_000) {
    return Response.json({ error: "Conversation is too large. Start a new chat." }, { status: 413 });
  }
  let body;
  try {
    body = JSON.parse(raw);
  } catch {
    return Response.json({ error: "Request must contain valid JSON." }, { status: 400 });
  }
  if (!Array.isArray(body?.messages) || body.messages.length === 0 || body.messages.length > 100
      || body.messages.some((m: { role?: unknown } | null) => m?.role !== "user" && m?.role !== "assistant")) {
    return Response.json({ error: "Provide between 1 and 100 user/assistant messages." }, { status: 400 });
  }
  const validated = await safeValidateUIMessages({ messages: body.messages, tools });
  if (!validated.success) {
    return Response.json({ error: "Conversation contains invalid messages or tool calls." }, { status: 400 });
  }
  if (!process.env.OPENAI_API_KEY) {
    return Response.json({ error: "The server's OpenAI API key is not configured." }, { status: 503 });
  }

  const result = streamText({
    model: openai(process.env.CHAT_MODEL || "gpt-5.4-mini"),
    instructions: INSTRUCTIONS,
    messages: await convertToModelMessages(validated.data, { tools, ignoreIncompleteToolCalls: true }),
    tools,
    stopWhen: isStepCount(8),
    abortSignal: req.signal,
  });

  return createUIMessageStreamResponse({
    stream: toUIMessageStream({ stream: result.stream }),
  });
}
