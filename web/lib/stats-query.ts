import sql, { cancellableQuery } from "./db";

export const MAX_ROWS = 50;
const MAX_CELL_CHARS = 200;

// Defence in depth only: the read-only role and read-only transaction are what
// actually prevent writes. This rejects obviously wrong SQL early, with a message
// the model can act on.
const FORBIDDEN = new RegExp(
  "\\b(" +
    [
      "insert", "update", "delete", "merge", "drop", "alter", "create", "truncate",
      "grant", "revoke", "copy", "call", "do", "lock", "vacuum", "set", "reset",
      "listen", "notify", "prepare", "execute", "into",
    ].join("|") +
    ")\\b",
  "i",
);

export class QueryRejected extends Error {}

// Ignore literal contents for keyword checks, while recognizing quoted function
// names. This is an early rejection layer, not a substitute for DB permissions.
function sqlCode(query: string): { code: string; identifiers: string[] } {
  let code = "";
  const identifiers: string[] = [];
  for (let i = 0; i < query.length;) {
    if (query.startsWith("--", i) || query.startsWith("/*", i)) {
      throw new QueryRejected("SQL comments are not allowed.");
    }
    if (/^[uU]&"/.test(query.slice(i))) {
      throw new QueryRejected("Unicode-escaped SQL identifiers are not supported.");
    }
    const quote = query[i];
    const dollar = quote === "$" ? query.slice(i).match(/^\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$/)?.[0] : undefined;
    if (dollar) {
      const end = query.indexOf(dollar, i + dollar.length);
      if (end < 0) throw new QueryRejected("Unterminated SQL string.");
      code += " ";
      i = end + dollar.length;
    } else if (quote === "'" || quote === '"') {
      const escaped = quote === "'" && /[eE]/.test(query[i - 1] ?? "") && !/[\w$]/.test(query[i - 2] ?? "");
      let content = "";
      let closed = false;
      for (i++; i < query.length; i++) {
        if (escaped && query[i] === "\\") { i++; continue; }
        if (query[i] === quote) {
          if (query[i + 1] === quote) { content += quote; i++; continue; }
          i++;
          closed = true;
          break;
        }
        content += query[i];
      }
      if (!closed) throw new QueryRejected("Unterminated SQL string or identifier.");
      if (quote === '"') identifiers.push(content.toLowerCase());
      code += " ";
    } else {
      code += query[i++];
    }
  }
  return { code, identifiers: [...identifiers, ...(code.match(/[A-Za-z_][A-Za-z_0-9$]*/g) ?? []).map((x) => x.toLowerCase())] };
}

export function checkSql(query: string): string {
  const q = query.trim().replace(/;\s*$/, "").trimEnd();
  if (!q) throw new QueryRejected("Query is empty.");
  const { code, identifiers } = sqlCode(q);
  if (code.includes(";")) throw new QueryRejected("Only a single statement is allowed.");
  if (!/^(select|with)\b/i.test(code)) throw new QueryRejected("Only SELECT queries are allowed.");
  const bad = code.match(FORBIDDEN);
  if (bad) throw new QueryRejected(`Keyword "${bad[1]}" is not allowed in a read-only query.`);
  if (identifiers.some((name) => /^(set_config|pg_notify|pg_(?:try_)?advisory_.*|pg_(?:cancel|terminate)_backend|lo_.*|lowrite)$/.test(name))) {
    throw new QueryRejected("Functions that change session state or have side effects are not allowed.");
  }
  return q;
}

function shorten(value: unknown): unknown {
  const text = typeof value === "object" && value !== null && !(value instanceof Date)
    ? JSON.stringify(value)
    : value;
  return typeof text === "string" && text.length > MAX_CELL_CHARS
    ? text.slice(0, MAX_CELL_CHARS) + "…"
    : text;
}

export type StatsResult = {
  sql: string;
  columns: string[];
  rows: Record<string, unknown>[];
  rowCount: number;
  truncated: boolean;
  durationMs: number;
};

export async function runStatsQuery(query: string, signal?: AbortSignal): Promise<StatsResult> {
  signal?.throwIfAborted();
  const checked = checkSql(query);
  // Wrapping enforces the row cap whatever LIMIT the model wrote; one extra row
  // tells us whether results were cut off.
  const wrapped = `SELECT * FROM (\n${checked}\n) AS scoutgpt_query LIMIT ${MAX_ROWS + 1}`;
  const started = Date.now();
  const result = await sql.begin("read only", async (tx) => {
    // Reset for each transaction even if another query changed a pooled session.
    await tx.unsafe("SET LOCAL statement_timeout = '5s'");
    return cancellableQuery(tx.unsafe(wrapped), signal);
  });
  const rows = result.slice(0, MAX_ROWS).map((row) =>
    Object.fromEntries(Object.entries(row).map(([k, v]) => [k, shorten(v)])),
  );
  return {
    sql: checked,
    columns: result.columns?.map((c) => c.name) ?? Object.keys(rows[0] ?? {}),
    rows,
    rowCount: rows.length,
    truncated: result.length > MAX_ROWS,
    durationMs: Date.now() - started,
  };
}
