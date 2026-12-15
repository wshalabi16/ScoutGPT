import postgres from "postgres";
import "./env";

// Read-only role, read-only transactions and a 5s timeout: three independent guards,
// so even a query that slips past the SQL checks cannot write or run away.
const sql = postgres(
  process.env.READONLY_DATABASE_URL ||
    "postgresql://scout_readonly:readonly@localhost:5432/scoutgpt",
  {
    max: 10,
    idle_timeout: 30,
    connect_timeout: 10,
    connection: { statement_timeout: 5000, default_transaction_read_only: true },
  },
);

export default sql;

export const QUERY_TIMEOUT_MS = 5000;

// A client-side cancellation deadline cannot be disabled by SQL session settings.
// It also lets Stop cancel an in-flight database tool, rather than just its UI.
export async function cancellableQuery<T>(
  query: PromiseLike<T> & { cancel(): void },
  signal?: AbortSignal,
): Promise<T> {
  signal?.throwIfAborted();
  const cancel = () => query.cancel();
  const timer = setTimeout(cancel, QUERY_TIMEOUT_MS);
  signal?.addEventListener("abort", cancel, { once: true });
  try {
    return await query;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", cancel);
  }
}

// The only tournament loaded so far: FIFA World Cup 2018.
export const COMPETITION_ID = 43;
export const SEASON_ID = 3;
