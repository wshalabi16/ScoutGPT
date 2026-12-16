"use client";

import type { InferUITools, ToolUIPart } from "ai";
import type { ReactNode } from "react";
import type { ReferenceChoice } from "@/lib/similar-players";
import type { ScoutTools } from "@/lib/tools";

export type ScoutToolPart = ToolUIPart<InferUITools<ScoutTools>>;

const CHOICE_NOTE: Record<ReferenceChoice, string> = {
  requested: "requested profile",
  only: "only profile in scope",
  latest: "most recent of several profiles",
};
type SqlPart = Extract<ScoutToolPart, { type: "tool-queryStats" }>;
type SearchPart = Extract<ScoutToolPart, { type: "tool-findSimilarPlayers" }>;

export function ToolCall({ part, active = false }: { part: ScoutToolPart; active?: boolean }) {
  const isSql = part.type === "tool-queryStats";
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface text-sm">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-border bg-surface-2 px-3 py-2">
        <span className="font-medium">{isSql ? "SQL query" : "Style search"}</span>
        <code className="font-mono text-xs text-muted">{isSql ? "queryStats" : "findSimilarPlayers"}</code>
        <span className="ml-auto">
          <Status part={part} active={active} />
        </span>
      </div>
      <div className="space-y-2 p-3">
        {part.type === "tool-queryStats" ? <SqlBody part={part} /> : <SearchBody part={part} />}
      </div>
    </div>
  );
}

function Chip({ tone, children }: { tone: "muted" | "accent" | "danger"; children: ReactNode }) {
  const tones = {
    muted: "bg-surface text-muted border-border",
    accent: "bg-accent-soft text-accent border-transparent",
    danger: "bg-danger-soft text-danger border-transparent",
  };
  return (
    <span className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>
      {children}
    </span>
  );
}

function Status({ part, active }: { part: ScoutToolPart; active: boolean }) {
  if (part.state === "input-streaming" || part.state === "input-available") {
    return <Chip tone="muted">{active ? "Running…" : "Stopped"}</Chip>;
  }
  if (part.state === "output-error") return <Chip tone="danger">Failed</Chip>;
  if (part.state !== "output-available") return null;
  if (part.type === "tool-queryStats") {
    const { rowCount, truncated, durationMs } = part.output;
    return (
      <Chip tone="accent">
        {rowCount} {rowCount === 1 ? "row" : "rows"}
        {truncated ? " (capped)" : ""} · {durationMs} ms
      </Chip>
    );
  }
  return <Chip tone="accent">{part.output.players.length} players · {part.output.durationMs} ms</Chip>;
}

const CLAUSES = /\s+(LEFT JOIN|INNER JOIN|JOIN|FROM|WHERE|GROUP BY|ORDER BY|HAVING|LIMIT|UNION ALL|UNION)\b/gi;

function formatSql(sql: string) {
  return sql.replace(CLAUSES, "\n$1");
}

function SqlBody({ part }: { part: SqlPart }) {
  const sql = part.input?.sql;
  return (
    <>
      {sql && (
        <pre className="max-h-64 overflow-auto rounded-md bg-surface-2 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words">
          {formatSql(sql)}
        </pre>
      )}
      {part.state === "output-available" && (
        <ResultTable
          columns={part.output.columns}
          rows={part.output.rows.map((r) => part.output.columns.map((c) => r[c]))}
          note={part.output.truncated ? "Only the first 50 rows were returned to the model." : undefined}
        />
      )}
      {part.state === "output-error" && <ErrorText text={part.errorText} />}
    </>
  );
}

function SearchBody({ part }: { part: SearchPart }) {
  const input = part.input;
  return (
    <>
      <div className="flex flex-wrap items-center gap-1.5">
        {input?.similarTo ? (
          <span>
            Players like <strong className="font-semibold">{input.similarTo}</strong>
          </span>
        ) : input?.description ? (
          <span className="italic">“{input.description}”</span>
        ) : null}
        {input?.positions?.map((p) => (
          <Chip key={p} tone="muted">{p}</Chip>
        ))}
      </div>
      {part.state === "output-available" && (
        <>
          {part.output.reference && (
            <p className="text-xs text-muted">
              Reference: {part.output.reference.name}, {part.output.reference.tournament} ({part.output.reference.team},{" "}
              {part.output.reference.position}, {part.output.reference.minutes} min;{" "}
              {CHOICE_NOTE[part.output.reference.choice]})
            </p>
          )}
          <ResultTable
            columns={["player", "team", "tournament", "position", "minutes", "similarity"]}
            rows={part.output.players.map((p) => [p.name, p.team, p.tournament, p.position, p.minutes, p.similarity.toFixed(3)])}
            titles={part.output.players.map((p) => p.profile)}
            note="Similarity is a style shortlist relative to each tournament's players, not a ranking. Hover a row to see the profile."
          />
        </>
      )}
      {part.state === "output-error" && <ErrorText text={part.errorText} />}
    </>
  );
}

function isNumeric(v: unknown) {
  return typeof v === "number" || (typeof v === "string" && v.trim() !== "" && !Number.isNaN(Number(v)));
}

function ResultTable({
  columns, rows, titles, note,
}: { columns: string[]; rows: unknown[][]; titles?: string[]; note?: string }) {
  if (rows.length === 0) return <p className="text-xs text-muted">No rows returned.</p>;
  return (
    <details className="group">
      <summary className="cursor-pointer select-none text-xs font-medium text-accent">
        <span className="group-open:hidden">Show</span>
        <span className="hidden group-open:inline">Hide</span> {rows.length} {rows.length === 1 ? "row" : "rows"}
      </summary>
      <div className="mt-2 max-h-80 overflow-auto rounded-md border border-border">
        <table className="min-w-full text-xs">
          <thead className="sticky top-0 bg-surface-2">
            <tr>
              {columns.map((c) => (
                <th key={c} className="px-2.5 py-1.5 text-left font-medium whitespace-nowrap">{c}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={i} title={titles?.[i]} className="border-t border-border">
                {row.map((cell, j) => (
                  <td
                    key={j}
                    className={`px-2.5 py-1.5 whitespace-nowrap tabular-nums ${isNumeric(cell) ? "text-right" : ""}`}
                  >
                    {cell === null || cell === undefined ? "—" : String(cell)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {note && <p className="mt-1.5 text-xs text-muted">{note}</p>}
    </details>
  );
}

function ErrorText({ text }: { text: string }) {
  return <p className="rounded-md bg-danger-soft px-3 py-2 text-xs text-danger">{text}</p>;
}
