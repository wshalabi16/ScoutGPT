import { connection } from "next/server";
import { Suspense } from "react";
import { Chat } from "@/components/chat";
import type { Tournament } from "@/lib/scope";
import { loadTournaments } from "@/lib/tournaments";

export default function Page() {
  return (
    <Suspense fallback={<Notice>Loading tournaments…</Notice>}>
      <ChatWithTournaments />
    </Suspense>
  );
}

async function ChatWithTournaments() {
  await connection();
  let tournaments: Tournament[] | null;
  try {
    tournaments = await loadTournaments();
  } catch {
    tournaments = null;
  }
  if (!tournaments) return <Notice>The database is unavailable. Check that it is running, then reload.</Notice>;
  if (tournaments.length === 0) return <Notice>No tournament has finished loading yet. Run the ingest, then reload.</Notice>;
  return <Chat tournaments={tournaments} />;
}

function Notice({ children }: { children: React.ReactNode }) {
  return <div className="flex h-full items-center justify-center p-4 text-sm text-muted">{children}</div>;
}
