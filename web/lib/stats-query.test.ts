import { afterAll, describe, expect, it } from "vitest";
import sql, { POOL_SIZE, withScope } from "./db";
import { checkSql, MAX_ROWS, QueryRejected, runStatsQuery } from "./stats-query";
import { hasEventsTable } from "./tournaments";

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
    "WITH totals(player_id, goals) AS (SELECT 1, 2) SELECT * FROM totals",
    "WITH RECURSIVE t(n) AS (VALUES (1)) SELECT * FROM t",
    "SELECT * FROM (SELECT 1 AS n) AS totals(n)",
    "SELECT ROUND(AVG(goals)::numeric, 2), COUNT(*) FILTER (WHERE goals > 0) FROM player_tournament_stats",
    "SELECT player_id, ROW_NUMBER() OVER (PARTITION BY team_id ORDER BY goals DESC) FROM player_tournament_stats",
    'SELECT pg_catalog."round"(1.25::numeric, 1)',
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
    ["SELECT query_to_xml('SELECT 1', true, false, '')", /Function.*not allowed/],
    ['SELECT pg_catalog."query_to_xml"(\'SELECT 1\', true, false, \'\')', /Function.*not allowed/],
    ["SELECT ts_stat('SELECT 1')", /Function.*not allowed/],
    ["SELECT dblink('db', 'SELECT 1')", /Function.*not allowed/],
    ["SELECT unknown_function(goals) FROM player_tournament_stats", /Function.*not allowed/],
  ])("rejects %s", (q, message) => {
    expect(() => checkSql(q)).toThrow(QueryRejected);
    expect(() => checkSql(q)).toThrow(message);
  });
});

// Opt in with SCOUTGPT_TEST_DATABASE_URL (any value), as for the Python tests. These
// connect through lib/db, i.e. as the read-only role the chat tool uses.
const withDb = process.env.SCOUTGPT_TEST_DATABASE_URL ? describe : describe.skip;
// Deployments and the CI snapshot have no raw events table.
const hasEvents = process.env.SCOUTGPT_TEST_DATABASE_URL ? await hasEventsTable() : false;

const WC2018 = "43:3";
const WC2022 = "43:106";
const BRAZIL_BELGIUM_2018 = 8650;

afterAll(() => sql.end());

withDb("runStatsQuery against PostgreSQL", () => {
  it("caps results and reports truncation", async () => {
    const result = await runStatsQuery("SELECT player_id FROM player_match_stats", WC2018);
    expect(result.rowCount).toBe(MAX_ROWS);
    expect(result.truncated).toBe(true);
  });

  it("returns column names and values", async () => {
    const result = await runStatsQuery(
      "SELECT p.player_name, s.goals FROM player_tournament_stats s JOIN players p USING (player_id) ORDER BY s.goals DESC, p.player_name LIMIT 1",
      WC2018,
    );
    expect(result.columns).toEqual(["player_name", "goals"]);
    expect(result.rows[0]).toEqual({ player_name: "Harry Kane", goals: 6 });
    expect(result.truncated).toBe(false);
  });

  it("kills queries that run longer than the timeout", async () => {
    await expect(runStatsQuery("SELECT pg_sleep(6)", WC2018)).rejects.toThrow(/statement timeout|canceling statement/);
  }, 15_000);

  it("cancels an in-flight tool and leaves its connection usable", async () => {
    const controller = new AbortController();
    const started = Date.now();
    const query = runStatsQuery("SELECT pg_sleep(3)", WC2018, controller.signal);
    const timer = setTimeout(() => controller.abort(), 100);
    try {
      await expect(query).rejects.toThrow(/canceling statement|abort/i);
      expect(Date.now() - started).toBeLessThan(2500);
      expect((await runStatsQuery("SELECT 1 AS ok", WC2018)).rows).toEqual([{ ok: 1 }]);
    } finally {
      clearTimeout(timer);
    }
  });

  it("sets the timeout for each tool transaction", async () => {
    const result = await runStatsQuery("SELECT current_setting('statement_timeout') AS timeout", WC2018);
    expect(result.rows).toEqual([{ timeout: "5s" }]);
  });
});

// The model may forget tournament filters; the database must still return only the scope.
withDb("tournament scope is enforced by the database", () => {
  const one = async (query: string, scope: string) => (await runStatsQuery(query, scope)).rows[0];

  it("an unfiltered top-scorer query answers for the scoped tournament only", async () => {
    const top = "SELECT p.player_name, s.goals FROM player_tournament_stats s JOIN players p USING (player_id) ORDER BY s.goals DESC LIMIT 1";
    expect(await one(top, WC2018)).toEqual({ player_name: "Harry Kane", goals: 6 });
    expect(await one(top, WC2022)).toMatchObject({ player_name: expect.stringContaining("Mbappé"), goals: 8 });
  });

  it.each(["player_tournament_stats", "player_profiles", "matches"])(
    "%s shows only the scoped tournament", async (table) => {
      const query = `SELECT DISTINCT competition_id || ':' || season_id AS t FROM ${table}`;
      expect((await runStatsQuery(query, WC2022)).rows).toEqual([{ t: WC2022 }]);
    },
  );

  it.each(["player_match_stats", ...(hasEvents ? ["events"] : [])])("%s hides other tournaments' matches", async (table) => {
    const query = `SELECT COUNT(*)::int AS n FROM ${table} WHERE match_id = ${BRAZIL_BELGIUM_2018}`;
    expect(await one(query, WC2022)).toEqual({ n: 0 });
    expect((await one(query, WC2018)).n).toBeGreaterThan(0);
  });

  it("an all-tournaments scope sees every ready men's tournament", async () => {
    const rows = (await runStatsQuery(
      "SELECT DISTINCT competition_id || ':' || season_id AS t FROM player_tournament_stats ORDER BY t", "all:male",
    )).rows.map((r) => r.t);
    expect(rows).toEqual(expect.arrayContaining([WC2018, WC2022]));
  });

  it("an unknown scope, or none at all, returns no rows", async () => {
    expect(await one("SELECT COUNT(*)::int AS n FROM matches", "99:99")).toEqual({ n: 0 });
    const [unscoped] = await sql`SELECT COUNT(*)::int AS n FROM matches`;
    expect(unscoped).toEqual({ n: 0 });
  });

  it("scopes direct player lookups without a stats join", async () => {
    const query = "SELECT COUNT(*)::int AS n FROM players WHERE player_name ILIKE '%Bellingham%'";
    expect(await one(query, WC2018)).toEqual({ n: 0 });
    expect((await one(query, WC2022)).n).toBeGreaterThan(0);
  });

  it("scopes direct team lookups without a matches join", async () => {
    const query = "SELECT team_name FROM teams WHERE team_name IN ('Canada', 'Panama')";
    expect((await runStatsQuery(query, WC2018)).rows).toEqual([{ team_name: "Panama" }]);
    expect((await runStatsQuery(query, WC2022)).rows).toEqual([{ team_name: "Canada" }]);
  });

  it("unscoped connections cannot read player or team rows", async () => {
    const [result] = await sql`SELECT (SELECT COUNT(*)::int FROM players) AS players,
                                    (SELECT COUNT(*)::int FROM teams) AS teams`;
    expect(result).toEqual({ players: 0, teams: 0 });
  });

  it("the model cannot change its own scope", async () => {
    await expect(runStatsQuery("SELECT set_config('scoutgpt.scope', 'all:male', false)", WC2018))
      .rejects.toThrow(QueryRejected);
  });

  it("rejects SQL-executing functions that can change scope indirectly", async () => {
    const query = `SELECT
      query_to_xml($q$SELECT set_config('scoutgpt.scope', '43:3', true)$q$, true, false, '')::text AS changed,
      query_to_xml($q$SELECT MAX(goals) AS goals FROM player_tournament_stats$q$, true, false, '')::text AS result`;
    await expect(runStatsQuery(query, WC2022)).rejects.toThrow(QueryRejected);
  });

  it("the tournaments view lists every ready tournament regardless of scope", async () => {
    const labels = (await runStatsQuery("SELECT label FROM tournaments", WC2022)).rows.map((r) => r.label);
    expect(labels).toEqual(expect.arrayContaining(["FIFA World Cup 2018", "FIFA World Cup 2022"]));
  });
});

withDb("only the server can choose the scope", () => {
  // These bypass checkSql on purpose: PostgreSQL itself must refuse to change the scope.
  const visible = "(SELECT string_agg(DISTINCT competition_id || ':' || season_id, ',') FROM player_tournament_stats)";

  it("the read-only role cannot call set_config", async () => {
    await expect(withScope(WC2022, (tx) => tx.unsafe("SELECT set_config('scoutgpt.scope', '43:3', true)")))
      .rejects.toMatchObject({ code: "42501" });
  });

  it("nor through a SQL-executing function", async () => {
    const nested = "SELECT query_to_xml($q$SELECT set_config('scoutgpt.scope', '43:3', true)$q$, true, false, '')";
    await expect(withScope(WC2022, (tx) => tx.unsafe(nested))).rejects.toMatchObject({ code: "42501" });
  });

  it("nor with SET inside a SQL-executing function", async () => {
    const nested = "SELECT query_to_xml($q$SET LOCAL scoutgpt.scope = '43:3'$q$, true, false, '')";
    await expect(withScope(WC2022, (tx) => tx.unsafe(nested))).rejects.toThrow(/SET is not allowed/);
  });

  it("the server's own scope and timeout still apply", async () => {
    const rows = await withScope(WC2022, (tx) => tx.unsafe(
      `SELECT current_setting('scoutgpt.scope') AS scope, current_setting('statement_timeout') AS timeout, ${visible} AS visible`,
    ));
    expect(rows[0]).toEqual({ scope: WC2022, timeout: "5s", visible: WC2022 });
  });

  it.each(["", "all", "all:mixed", "43:3,43:106", "43:3'; RESET ALL; SELECT '"])(
    "rejects the malformed scope %j before running anything", async (scope) => {
      let ran = false;
      await expect(withScope(scope, async () => { ran = true; })).rejects.toThrow(/Invalid scope/);
      expect(ran).toBe(false);
    },
  );

  it("does not leak scope to the next use of a pooled connection", async () => {
    const [{ pid }] = await withScope(WC2022, (tx) => tx`SELECT pg_backend_pid() AS pid`);
    // Reserving the whole pool guarantees the connection just used is among those checked.
    const reserved = await Promise.all(Array.from({ length: POOL_SIZE }, () => sql.reserve()));
    try {
      const rows = await Promise.all(reserved.map(async (conn) => (await conn.unsafe(
        `SELECT pg_backend_pid() AS pid, current_setting('scoutgpt.scope', true) AS scope, ${visible} AS visible`))[0]));
      expect(rows.map((r) => r.pid)).toContain(pid);
      expect(rows.filter((r) => r.scope || r.visible)).toEqual([]);
    } finally {
      reserved.forEach((conn) => conn.release());
    }
  });
});

withDb("database write protection", () => {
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
