"use client";

import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { useOlderNotes } from "@/lib/hooks/use-older-notes";

/** "Load older notes" under a record's notes, while the API has older ones. */
export function LoadOlderNotes({ notes }: { notes: Pick<ReturnType<typeof useOlderNotes>, "hasOlder" | "loading" | "loadOlder"> }) {
  if (!notes.hasOlder) return null;
  return (
    <Button size="sm" variant="ghost" className="mt-2 w-full gap-1.5 text-xs" disabled={notes.loading} onClick={() => void notes.loadOlder()}>
      {notes.loading && <Loader2 className="size-3 animate-spin" aria-hidden />}
      {notes.loading ? "Loading older notes…" : "Load older notes"}
    </Button>
  );
}
