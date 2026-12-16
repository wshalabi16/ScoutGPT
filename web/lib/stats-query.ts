import { cancellableQuery, withScope } from "./db";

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

// SELECT functions can execute SQL stored inside strings (query_to_xml, ts_stat,
// dblink, ...). A denylist of write keywords or set_config alone cannot protect
// the transaction's scope. Only these reporting functions may appear in model SQL.
const REPORT_FUNCTIONS = new Set(`
  abs avg bool_and bool_or ceil ceiling char_length character_length coalesce concat concat_ws count cume_dist
  current_database current_schema current_setting current_time current_timestamp date_part date_trunc dense_rank
  exp extract first_value floor generate_series greatest grouping is_progressive
  json_agg json_build_array json_build_object json_object_agg jsonb_agg
  jsonb_array_elements jsonb_array_elements_text jsonb_array_length jsonb_build_array
  jsonb_build_object jsonb_each jsonb_each_text jsonb_extract_path jsonb_extract_path_text
  jsonb_object_agg jsonb_object_keys lag last_value lead least left length ln log lower
  ltrim max min mod nth_value ntile nullif percent_rank percentile_cont percentile_disc
  now pg_backend_pid pg_sleep pg_typeof position pow power rank regexp_match regexp_matches regexp_replace replace
  right round row_number rtrim split_part sqrt stddev stddev_pop stddev_samp string_agg
  string_to_array strpos substr substring sum to_char to_date to_json to_jsonb
  translate trim trunc unaccent unnest upper var_pop var_samp variance width_bucket
`.trim().split(/\s+/));
const SQL_FORMS = new Set(`
  all and any array as by case distinct else except exists filter for from group in intersect join
  lateral not offset on or order over partition row select sets some then using values
  union when where with cast
`.trim().split(/\s+/));
const SQL_TYPES = new Set(`
  bigint bit bool boolean bytea char character date decimal double float float4 float8
  int int2 int4 int8 integer interval json jsonb numeric precision real smallint text
  time timestamp uuid varbit varchar varying vector
`.trim().split(/\s+/));
type Token = { kind: "word" | "quoted" | "literal" | "symbol"; value: string };

function isColumnList(tokens: Token[], start: number): boolean {
  // CTE declarations and derived-table aliases are not function calls:
  // WITH totals(player_id, goals) AS (...), or FROM (...) AS totals(player_id, goals).
  let end = start + 2;
  for (; end < tokens.length; end++) {
    const t = tokens[end];
    if (t.value === ")") break;
    const expectName = (end - start) % 2 === 0;
    if (expectName ? t.kind !== "word" && t.kind !== "quoted" : t.value !== ",") return false;
  }
  if (end === start + 2 || end === tokens.length || (end - start) % 2 === 0) return false;
  const previous = tokens[start - 1]?.value;
  if (previous === "as" || previous === ")") return true;
  if (!["with", "recursive", ","].includes(previous)) return false;
  return tokens[end + 1]?.value === "as" && ["(", "materialized", "not"].includes(tokens[end + 2]?.value);
}

function checkFunctions(tokens: Token[]) {
  for (let i = 0; i < tokens.length - 1; i++) {
    const t = tokens[i];
    if ((t.kind !== "word" && t.kind !== "quoted") || tokens[i + 1].value !== "(") continue;
    if (REPORT_FUNCTIONS.has(t.value) || SQL_TYPES.has(t.value)) continue;
    if (t.kind === "word" && tokens[i - 1]?.value !== "." && SQL_FORMS.has(t.value)) continue;
    if (isColumnList(tokens, i)) continue;
    throw new QueryRejected(`Function "${t.value}" is not allowed. Use reporting aggregates, math, text or JSON functions.`);
  }
}

// Ignore literal contents for keyword checks, while recognizing quoted function
// names. This is an early rejection layer, not a substitute for DB permissions.
function sqlCode(query: string): { code: string; identifiers: string[]; tokens: Token[] } {
  let code = "";
  const tokens: Token[] = [];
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
      tokens.push({ kind: "literal", value: "" });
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
      tokens.push({ kind: quote === '"' ? "quoted" : "literal", value: quote === '"' ? content.toLowerCase() : "" });
      code += " ";
    } else {
      const word = query.slice(i).match(/^[A-Za-z_\u0080-\uFFFF][A-Za-z_0-9$\u0080-\uFFFF]*/)?.[0];
      if (word) {
        tokens.push({ kind: "word", value: word.toLowerCase() });
        code += word;
        i += word.length;
      } else {
        if (!/\s/.test(query[i])) tokens.push({ kind: "symbol", value: query[i] });
        code += query[i++];
      }
    }
  }
  return { code, tokens, identifiers: tokens.filter((t) => t.kind === "word" || t.kind === "quoted").map((t) => t.value) };
}

export function checkSql(query: string): string {
  const q = query.trim().replace(/;\s*$/, "").trimEnd();
  if (!q) throw new QueryRejected("Query is empty.");
  const { code, identifiers, tokens } = sqlCode(q);
  if (code.includes(";")) throw new QueryRejected("Only a single statement is allowed.");
  if (!/^(select|with)\b/i.test(code)) throw new QueryRejected("Only SELECT queries are allowed.");
  const bad = code.match(FORBIDDEN);
  if (bad) throw new QueryRejected(`Keyword "${bad[1]}" is not allowed in a read-only query.`);
  if (identifiers.some((name) => /^(set_config|pg_notify|pg_(?:try_)?advisory_.*|pg_(?:cancel|terminate)_backend|lo_.*|lowrite)$/.test(name))) {
    throw new QueryRejected("Functions that change session state or have side effects are not allowed.");
  }
  checkFunctions(tokens);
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

/** Runs model-written SQL. `scope` limits what the database lets it see (see withScope). */
export async function runStatsQuery(query: string, scope: string, signal?: AbortSignal): Promise<StatsResult> {
  signal?.throwIfAborted();
  const checked = checkSql(query);
  // Wrapping enforces the row cap whatever LIMIT the model wrote; one extra row
  // tells us whether results were cut off.
  const wrapped = `SELECT * FROM (\n${checked}\n) AS scoutgpt_query LIMIT ${MAX_ROWS + 1}`;
  const started = Date.now();
  const result = await withScope(scope, (tx) => cancellableQuery(tx.unsafe(wrapped), signal));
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
