"use client";

import { useChat } from "@ai-sdk/react";
import { isToolUIPart, type InferUITools, type UIDataTypes, type UIMessage } from "ai";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ToolCall, type ScoutToolPart } from "@/components/tool-call";
import type { tools } from "@/lib/tools";

type ScoutMessage = UIMessage<unknown, UIDataTypes, InferUITools<typeof tools>>;

const EXAMPLES = [
  "Who scored the most non-shootout goals, and how did their xG compare?",
  "Which centre-backs made the most progressive passes per 90 (min. 270 minutes)?",
  "Who plays most like Luka Modrić?",
  "Find me a high-pressing forward.",
];

export default function Chat() {
  const [input, setInput] = useState("");
  const { messages, sendMessage, status, stop, error, regenerate } = useChat<ScoutMessage>();
  const busy = status === "submitted" || status === "streaming";
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, status]);

  function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    sendMessage({ text: trimmed });
    setInput("");
  }

  return (
    <div className="flex h-full flex-col">
      <header className="border-b border-border bg-surface">
        <div className="mx-auto flex max-w-3xl items-baseline gap-3 px-4 py-3">
          <h1 className="text-lg font-semibold tracking-tight">ScoutGPT</h1>
          <p className="text-sm text-muted">2018 World Cup · StatsBomb open data</p>
        </div>
      </header>

      <main className="flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
          {messages.length === 0 && (
            <div className="space-y-4 pt-8">
              <div>
                <h2 className="text-xl font-semibold tracking-tight">Ask about any player at the 2018 World Cup</h2>
                <p className="mt-1 text-sm text-muted">
                  Exact stats come from SQL over the tournament data; style questions use similarity
                  search over player profiles. Each answer shows which tool ran and what it returned.
                </p>
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                {EXAMPLES.map((q) => (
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
              <button onClick={() => regenerate()} className="ml-auto font-medium underline">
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
          . Answers come only from the 2018 World Cup dataset; small tournament samples apply.
        </p>
      </footer>
    </div>
  );
}
