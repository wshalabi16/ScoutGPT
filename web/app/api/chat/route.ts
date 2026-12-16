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
import { parseScope, type Scope, type Tournament } from "@/lib/scope";
import { makeTools } from "@/lib/tools";
import { hasEventsTable, loadStages, loadTournaments } from "@/lib/tournaments";

function instructions(scope: Scope, tournaments: Tournament[]) {
  const coverage = tournaments.map((t) => t.label).join("; ");
  return `You are ScoutGPT, a football scouting assistant built on StatsBomb open data.

- Loaded data: these complete international tournaments: ${coverage}.
- This conversation is limited to: ${scope.label}. The tools can only see that scope. If the user asks about a loaded tournament outside it, say it is outside the selected tournament and always tell them to switch the tournament picker above the chat (this starts a new conversation).
- Answer only from tool results. Never state a statistic that did not come from a tool call in this conversation; if the tools return nothing, say so.
- Exact numbers, rankings, comparisons and filters: queryStats. Playing style and "players like X": findSimilarPlayers. Combine them when useful, e.g. a style shortlist followed by a stats check.
- Always start requests for players similar to a named player with findSimilarPlayers(similarTo). For a role plus a style (for example, wingers who beat opponents one-on-one), start with findSimilarPlayers(description, positions), then queryStats if exact statistics are needed.
- Always say which tournament each statistic comes from.${scope.kind === "all" ? " Several tournaments are in scope: keep each player's numbers per tournament and do not add them up unless explicitly asked." : ""}
- If a tool returns an error, read it, fix your input and retry, at most twice.
- If a player name is ambiguous (several different players match), list the candidates and ask which one the user means. Never pick one silently.
- Begin every player-based style answer by stating the reference player's name and reference.tournament from the tool result (for example, "Using Modrić's UEFA Euro 2024 profile"). Do this even when the user did not specify a tournament.
- Style similarity across tournaments means a similar style relative to each tournament's own players, not equal ability or change over time.
- There is no club football, no tournaments other than those listed, nothing outside them, and no transfers, injuries, ages or market values. When asked, say plainly that it is not in the data; do not guess or use outside knowledge as if it were data.
- Injury questions: decline without calling tools. Zero minutes, a missing appearance, substitutions, cards and stoppages do not establish injury or availability. Never offer them as injury proxies or list players as possibly injured. player_match_stats is not a squad or injury register.
- Teams play 3 to 7 matches in a tournament, so samples are small. Mention minutes played when they matter and caveat small samples.
- Similarity search gives a style shortlist; do not over-interpret small differences in similarity scores.
- Be concise. Use markdown tables for stats on several players.`;
}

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

  const tournaments = await loadTournaments().catch(() => null);
  if (!tournaments) {
    return Response.json({ error: "The tournament database is unavailable. Try again shortly." }, { status: 503 });
  }
  const scope = parseScope(body.scope, tournaments);
  if (!scope) {
    return Response.json({ error: "Choose a tournament: the requested scope is missing or not loaded." }, { status: 400 });
  }

  const metadata = await Promise.all([loadStages(scope.key), hasEventsTable()]).catch(() => null);
  if (!metadata) {
    return Response.json({ error: "The tournament database is unavailable. Try again shortly." }, { status: 503 });
  }
  const [stages, hasEvents] = metadata;
  const tools = makeTools({ scope, tournaments, stages, hasEvents });

  const validated = await safeValidateUIMessages({ messages: body.messages, tools });
  if (!validated.success) {
    return Response.json({ error: "Conversation contains invalid messages or tool calls." }, { status: 400 });
  }
  if (!process.env.OPENAI_API_KEY) {
    return Response.json({ error: "The server's OpenAI API key is not configured." }, { status: 503 });
  }

  const result = streamText({
    model: openai(process.env.CHAT_MODEL || "gpt-5.4-mini"),
    // Reduce sampling variability; temperature 0 does not guarantee identical answers. The SDK drops
    // temperature for GPT-5 models unless reasoning effort is explicitly "none".
    temperature: 0,
    providerOptions: { openai: { reasoningEffort: "none" } },
    instructions: instructions(scope, tournaments),
    messages: await convertToModelMessages(validated.data, { tools, ignoreIncompleteToolCalls: true }),
    tools,
    stopWhen: isStepCount(8),
    abortSignal: req.signal,
  });

  return createUIMessageStreamResponse({
    stream: toUIMessageStream({ stream: result.stream }),
  });
}
