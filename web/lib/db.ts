import postgres from "postgres";
import "./env";

// Read-only role, read-only transactions and a 5s timeout: three independent guards,
// so even a query that slips past the SQL checks cannot write or run away.
export const POOL_SIZE = 10;

const sql = postgres(
  process.env.READONLY_DATABASE_URL ||
    "postgresql://scout_readonly:readonly@localhost:5432/scoutgpt",
  {
    max: POOL_SIZE,
    idle_timeout: 30,
    connect_timeout: 10,
    connection: { statement_timeout: 5000, default_transaction_read_only: true },
  },
);

export default sql;

export const QUERY_TIMEOUT_MS = 5000;

const SCOPE_PATTERN = /^(?:all:(?:male|female)|\d+:\d+)$/;

/**
 * Runs `fn` in a read-only transaction limited to one scope ("43:106", "all:male", ...).
 * Row-level security in the database hides rows from other tournaments; with no scope set
 * it hides everything. Both settings are transaction-local, so pooled connections stay clean.
 * The read-only role cannot call set_config() (migration 007), and SQL run inside a query
 * cannot use SET, so only this SET LOCAL can choose the scope.
 */
export function withScope<T>(scope: string, fn: (tx: postgres.TransactionSql) => Promise<T>): Promise<T> {
  // SET takes no bind parameters, so the value is inlined only after this strict check.
  if (!SCOPE_PATTERN.test(scope)) return Promise.reject(new Error(`Invalid scope: ${JSON.stringify(scope)}`));
  return sql.begin("read only", async (tx) => {
    await tx.unsafe("SET LOCAL statement_timeout = '5s'");
    await tx.unsafe(`SET LOCAL scoutgpt.scope = '${scope}'`);
    return fn(tx);
  }) as Promise<T>;
}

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
