import { afterAll, describe, expect, it } from "vitest";
import sql from "./db";
import { checkSql, MAX_ROWS, QueryRejected, runStatsQuery } from "./stats-query";

describe("checkSql", () => {
  it.each([
    "SELECT 1",
    "select goals from player_tournament_stats",
    "WITH t AS (SELECT 1 AS x) SELECT x FROM t",
    "SELECT 1;",
    "SELECT player_name FROM players WHERE player_name = 'updated_at'",
    "SELECT 'update; -- not SQL' AS note",
    "SELECT $$delete /* just text */;$$ AS note",
    'SELECT "update" FROM "some_table"',
    "SELECT 'O''Brien' AS name",
    "SELECT E'it\\'s fine; -- still text' AS note",
  ])("accepts %s", (q) => {
    expect(() => checkSql(q)).not.toThrow();
  });

  it("strips a trailing semicolon", () => {
    expect(checkSql("SELECT 1 ;  ")).toBe("SELECT 1");
  });

  it.each([
    ["", /empty/],
    ["SELECT 1; SELECT 2", /single statement/],
    ["SELECT 1; DROP TABLE players", /single statement/],
    ["SELECT 1 -- hi", /comments/],
    ["SELECT /* x */ 1", /comments/],
    ["DELETE FROM players", /Only SELECT/],
    ["EXPLAIN ANALYZE SELECT 1", /Only SELECT/],
    ["WITH gone AS (DELETE FROM players RETURNING *) SELECT * FROM gone", /delete/i],
    ["SELECT * INTO copy FROM players", /into/i],
    ["SELECT 1;;;", /single statement/],
    ["SELECT 'not closed", /Unterminated/],
    ["SELECT $tag$not closed", /Unterminated/],
    ["SELECT set_config('statement_timeout', '0', false)", /side effects/],
    ['SELECT pg_catalog."set_config"(\'search_path\', \'public\', false)', /side effects/],
    ['SELECT U&"set\\005fconfig"(\'statement_timeout\', \'0\', false)', /Unicode/],
    ["SELECT pg_advisory_lock(1)", /side effects/],
    ["SELECT pg_try_advisory_xact_lock(1)", /side effects/],
    ["SELECT pg_notify('channel', 'message')", /side effects/],
    ["SELECT pg_cancel_backend(123)", /side effects/],
    ["SELECT lo_create(0)", /side effects/],
  ])("rejects %s", (q, message) => {
    expect(() => checkSql(q)).toThrow(QueryRejected);
    expect(() => checkSql(q)).toThrow(message);
  });
});

// Opt in with SCOUTGPT_TEST_DATABASE_URL (any value), as for the Python tests. These
// connect through lib/db, i.e. as the read-only role the chat tool uses.
const withDb = process.env.SCOUTGPT_TEST_DATABASE_URL ? describe : describe.skip;

withDb("runStatsQuery against PostgreSQL", () => {
  afterAll(() => sql.end());

  it("caps results and reports truncation", async () => {
    const result = await runStatsQuery("SELECT event_id FROM events");
    expect(result.rowCount).toBe(MAX_ROWS);
    expect(result.truncated).toBe(true);
  });

  it("returns column names and values", async () => {
    const result = await runStatsQuery(
      "SELECT p.player_name, s.goals FROM player_tournament_stats s JOIN players p USING (player_id) ORDER BY s.goals DESC, p.player_name LIMIT 1",
    );
    expect(result.columns).toEqual(["player_name", "goals"]);
    expect(result.rows[0]).toEqual({ player_name: "Harry Kane", goals: 6 });
    expect(result.truncated).toBe(false);
  });

  it("kills queries that run longer than the timeout", async () => {
    await expect(runStatsQuery("SELECT pg_sleep(6)")).rejects.toThrow(/statement timeout|canceling statement/);
  }, 15_000);

  it("cancels an in-flight tool and leaves its connection usable", async () => {
    const controller = new AbortController();
    const started = Date.now();
    const query = runStatsQuery("SELECT pg_sleep(3)", controller.signal);
    const timer = setTimeout(() => controller.abort(), 100);
    try {
      await expect(query).rejects.toThrow(/canceling statement|abort/i);
      expect(Date.now() - started).toBeLessThan(2500);
      expect((await runStatsQuery("SELECT 1 AS ok")).rows).toEqual([{ ok: 1 }]);
    } finally {
      clearTimeout(timer);
    }
  });

  it("sets the timeout for each tool transaction", async () => {
    const result = await runStatsQuery("SELECT current_setting('statement_timeout') AS timeout");
    expect(result.rows).toEqual([{ timeout: "5s" }]);
  });

  // These bypass checkSql on purpose: even unvalidated SQL on this connection cannot write.
  it("cannot write even when the SQL checks are bypassed", async () => {
    await expect(sql.unsafe("DELETE FROM teams WHERE false")).rejects.toThrow(/read-only|permission denied/);
  });

  it("cannot write even after turning off read-only mode", async () => {
    await expect(
      sql.begin(async (tx) => {
        await tx.unsafe("SET TRANSACTION READ WRITE");
        await tx.unsafe("DELETE FROM teams WHERE false");
      }),
    ).rejects.toThrow(/permission denied/);
  });
});
