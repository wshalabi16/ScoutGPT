"use client";

import { useChat } from "@ai-sdk/react";
import { isToolUIPart, type InferUITools, type UIDataTypes, type UIMessage } from "ai";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ToolCall, type ScoutToolPart } from "@/components/tool-call";
import { ALL_LABELS, defaultScopeKey, parseScope, type Gender, type Tournament } from "@/lib/scope";
import type { ScoutTools } from "@/lib/tools";

type ScoutMessage = UIMessage<unknown, UIDataTypes, InferUITools<ScoutTools>>;

const EXAMPLES: Record<Gender, string[]> = {
  male: [
    "Who scored the most goals, and how did their xG compare?",
    "Which centre-backs made the most progressive passes per 90 (min. 270 minutes)?",
    "Who plays most like Luka Modrić?",
    "Find me a high-pressing forward.",
  ],
  female: [
    "Who scored the most goals, and how did their xG compare?",
    "Which centre-backs made the most progressive passes per 90 (min. 270 minutes)?",
    "Who plays most like Aitana Bonmatí?",
    "Find me a high-pressing forward.",
  ],
};

const GENDERS: { gender: Gender; label: string }[] = [
  { gender: "male", label: "Men's" },
  { gender: "female", label: "Women's" },
];

export function Chat({ tournaments }: { tournaments: Tournament[] }) {
  const [scopeKey, setScopeKey] = useState(() => defaultScopeKey(tournaments)!);
  const [input, setInput] = useState("");
  const { messages, setMessages, sendMessage, status, stop, error, clearError, regenerate } =
    useChat<ScoutMessage>();
  // Every request, including retries, carries the scope the conversation was started in.
  const requestOptions = { body: { scope: scopeKey } };
  const busy = status === "submitted" || status === "streaming";
  const bottomRef = useRef<HTMLDivElement>(null);
  const scope = parseScope(scopeKey, tournaments)!;

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, status]);

  function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    sendMessage({ text: trimmed }, requestOptions);
    setInput("");
  }

  // Earlier answers hold tool results from the old scope, so a new scope starts a new conversation.
  async function changeScope(next: string) {
    if (next === scopeKey) return;
    if (messages.length > 0 && !window.confirm("Switching tournament starts a new conversation. Continue?")) return;
    // stop() waits for queued stream updates; clearing first can let an old
    // response repopulate the new tournament's conversation.
    await stop();
    setMessages([]);
    clearError();
    setInput("");
    setScopeKey(next);
  }

  return (
    <div className="flex h-full flex-col">
      <header className="border-b border-border bg-surface">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
          <h1 className="text-lg font-semibold tracking-tight">ScoutGPT</h1>
          <p className="text-sm text-muted">StatsBomb open data</p>
          <label className="ml-auto flex min-w-0 items-center gap-2 text-sm">
            <span className="text-muted">Tournament</span>
            <select
              value={scopeKey}
              onChange={(e) => changeScope(e.currentTarget.value)}
              className="min-w-0 max-w-[16rem] rounded-lg border border-border bg-background px-2 py-1.5 text-sm outline-none focus:border-accent"
            >
              {GENDERS.filter(({ gender }) => tournaments.some((t) => t.gender === gender)).map(({ gender, label }) => (
                <optgroup key={gender} label={label}>
                  <option value={`all:${gender}`}>{ALL_LABELS[gender]}</option>
                  {tournaments.filter((t) => t.gender === gender).map((t) => (
                    <option key={t.key} value={t.key}>{t.label}</option>
                  ))}
                </optgroup>
              ))}
            </select>
          </label>
        </div>
      </header>

      <main className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
          {messages.length === 0 && (
            <div className="space-y-4 pt-8">
              <div>
                <h2 className="text-xl font-semibold tracking-tight">Ask about any player in {scope.label}</h2>
                <p className="mt-1 text-sm text-muted">
                  Exact stats come from SQL over the tournament data; style questions use similarity
                  search over player profiles. Each answer shows which tool ran and what it returned.
                  Changing the tournament starts a new conversation.
                </p>
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                {EXAMPLES[scope.gender].map((q) => (
                  <button
                    key={q}
                    onClick={() => send(q)}
                    className="rounded-lg border border-border bg-surface px-3 py-2.5 text-left text-sm transition-colors hover:border-accent hover:bg-accent-soft"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((message) =>
            message.role === "user" ? (
              <div key={message.id} className="flex justify-end">
                <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-accent px-4 py-2.5 text-sm whitespace-pre-wrap text-white dark:text-[#0d0f0e]">
                  {message.parts.map((part) => (part.type === "text" ? part.text : "")).join("")}
                </div>
              </div>
            ) : (
              <div key={message.id} className="space-y-3">
                {message.parts.map((part, i) => {
                  if (isToolUIPart(part)) {
                    return <ToolCall key={part.toolCallId} part={part as ScoutToolPart} active={busy && message.id === messages.at(-1)?.id} />;
                  }
                  if (part.type === "text" && part.text) {
                    return (
                      <div key={i} className="answer text-[15px]">
                        <ReactMarkdown
                          remarkPlugins={[remarkGfm]}
                          components={{ table: (props) => <div className="table-wrap"><table {...props} /></div> }}
                        >
                          {part.text}
                        </ReactMarkdown>
                      </div>
                    );
                  }
                  return null;
                })}
              </div>
            ),
          )}

          {status === "submitted" && <p className="text-sm text-muted">Thinking…</p>}

          {error && (
            <div className="flex items-center gap-3 rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">
              <span>Something went wrong: {error.message}</span>
              <button onClick={() => regenerate(requestOptions)} className="ml-auto font-medium underline">
                Retry
              </button>
            </div>
          )}
          <div ref={bottomRef} />
        </div>
      </main>

      <footer className="border-t border-border bg-surface">
        <form
          className="mx-auto flex max-w-3xl gap-2 px-4 pt-3"
          onSubmit={(e) => {
            e.preventDefault();
            send(input);
          }}
        >
          <input
            value={input}
            onChange={(e) => setInput(e.currentTarget.value)}
            placeholder="Ask about players, stats or playing styles…"
            aria-label="Your question"
            className="min-w-0 flex-1 rounded-lg border border-border bg-background px-3 py-2 text-sm outline-none focus:border-accent"
          />
          {busy ? (
            <button
              type="button"
              onClick={() => stop()}
              className="rounded-lg border border-border px-4 py-2 text-sm font-medium"
            >
              Stop
            </button>
          ) : (
            <button
              type="submit"
              disabled={!input.trim()}
              className="rounded-lg bg-accent px-4 py-2 text-sm font-medium text-white disabled:opacity-40 dark:text-[#0d0f0e]"
            >
              Ask
            </button>
          )}
        </form>
        <p className="mx-auto max-w-3xl px-4 pt-2 pb-3 text-xs text-muted">
          Data:{" "}
          <a href="https://github.com/statsbomb/open-data" className="underline" target="_blank" rel="noreferrer">
            StatsBomb Open Data
          </a>
          . Answers come only from the selected tournaments; tournament samples are small.
        </p>
      </footer>
    </div>
  );
}
