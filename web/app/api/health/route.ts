import { connection } from "next/server";
import sql from "@/lib/db";
import { hasEventsTable, loadTournaments } from "@/lib/tournaments";

export async function GET() {
  await connection();

  try {
    const [info] = await sql`
      SELECT current_user AS db_user,
             (SELECT extversion FROM pg_extension WHERE extname = 'vector') AS pgvector_version
    `;
    const [tournaments, hasEvents] = await Promise.all([loadTournaments(), hasEventsTable()]);
    return Response.json({
      status: "ok",
      ...info,
      has_events: hasEvents,
      tournaments: tournaments.map((t) => ({ key: t.key, label: t.label, gender: t.gender, matches: t.matches })),
    });
  } catch (err) {
    return Response.json(
      { status: "error", message: (err as Error).message },
      { status: 503 },
    );
  }
}
