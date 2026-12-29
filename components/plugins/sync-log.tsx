"use client";
import { useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { SyncEvent } from "@/lib/api/plugins-types";
import { useSetupHeld } from "@/lib/company/use-setup-held";
import { Button } from "@/components/ui/button";
import { cn, formatDateTime } from "@/lib/utils";

/** What arrived on one connection, newest first: what became of it, in which CRM, and a retry. */
export function SyncLog({ connectionId, onChanged, what = "lead" }: { connectionId: string; onChanged?: () => void; what?: "lead" | "payment" }) {
  const [before, setBefore] = useState<string | null>(null);
  const path = `/plugins/connections/${connectionId}/events?limit=25${before ? `&before_id=${before}` : ""}`;
  const events = useApi<SyncEvent[]>(path);
  const held = useSetupHeld();
  const [busy, setBusy] = useState<string | null>(null);
  const rows = events.data ?? [];

  async function retry(event: SyncEvent) {
    setBusy(event.id);
    try {
      await api(`/plugins/connections/${connectionId}/events/${event.id}/retry`, { method: "POST" });
      toast.success(what === "payment" ? "Tried again. The result is in the log." : "Sent again. It is processed in a few seconds.");
      events.reload();
      onChanged?.();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Sync log</h3>
        <Button size="sm" variant="ghost" onClick={() => { setBefore(null); events.reload(); }}>Refresh</Button>
      </div>
      {events.error && <p role="alert" className="text-xs text-danger">{events.error}</p>}
      {events.loading && !events.data && <p role="status" className="text-xs text-muted-foreground">Loading…</p>}
      {!events.loading && rows.length === 0 && !events.error && (
        <p className="border border-dashed border-border p-3 text-xs text-muted-foreground">{what === "payment" ? "No payments received yet." : "Nothing received yet. Send a test lead to see it here."}</p>
      )}
      <ul className="flex flex-col">
        {rows.map((event) => (
          <li key={event.id} className="flex flex-wrap items-start justify-between gap-2 border-t border-border py-2 text-xs">
            <div className="min-w-0 flex-1">
              <p className={cn("font-medium", event.status === "failed" ? "text-danger" : event.result === "not_routed" ? "text-warning" : "text-foreground")}>
                {event.summary}
              </p>
              <p className="text-muted-foreground">
                {formatDateTime(event.receivedAt)}
                {event.crmName && <> · {event.crmName}</>}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {event.leadId && !held && (
                <Link href={`/leads/${event.leadId}?workspace=crm-sales`} className="text-accent hover:underline">
                  Open lead in CRM &amp; Sales
                </Link>
              )}
              {event.retryable && (
                <Button size="sm" variant="secondary" disabled={busy === event.id} onClick={() => void retry(event)}>
                  {busy === event.id ? "Retrying…" : "Retry"}
                </Button>
              )}
            </div>
          </li>
        ))}
      </ul>
      <div className="flex gap-2">
        {before && <Button size="sm" variant="ghost" onClick={() => setBefore(null)}>Newest</Button>}
        {rows.length === 25 && <Button size="sm" variant="ghost" onClick={() => setBefore(rows.at(-1)!.id)}>Older</Button>}
      </div>
    </div>
  );
}
