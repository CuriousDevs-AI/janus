"use client";

import { useEffect, useState } from "react";
import { GitMerge, XCircle, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { DuplicateGroup, DuplicateScan } from "@/lib/api/types";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { formatRelativeTime } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatPhone } from "@/lib/phone";

const MATCH: Record<string, string> = {
  email: "Same email",
  phone: "Same phone number",
  name_company: "Same name at the same company",
  similar_name: "Very similar name, same company or email domain",
};

export function DuplicateDetector() {
  const session = useSession();
  const writable = can(session, "leads:write");
  const groups = useApi<DuplicateGroup[]>("/duplicates/contact");
  const scan = useApi<DuplicateScan>("/duplicates/scan");
  const [busy, setBusy] = useState<string | null>(null);
  const scanning = scan.data?.scanning ?? false;

  // While a check waits or runs, look again every few seconds; show what it found once done.
  const { reload: reloadScan } = scan;
  const { reload: reloadGroups } = groups;
  useEffect(() => {
    if (!scanning) return;
    const timer = window.setInterval(reloadScan, 3000);
    return () => {
      window.clearInterval(timer);
      reloadGroups();
    };
  }, [scanning, reloadScan, reloadGroups]);

  async function scanNow() {
    try {
      await api("/duplicates/scan", { method: "POST" });
      reloadScan();
    } catch (e) {
      toast.error(message(e));
    }
  }

  const pending = (groups.data ?? []).filter((g) => g.status === "pending");

  async function merge(groupId: string, winnerId: string) {
    setBusy(groupId);
    try {
      await api(`/duplicates/${groupId}/merge`, {
        method: "POST",
        body: JSON.stringify({ winnerId }),
      });
      toast.success("Records merged");
      groups.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(null);
    }
  }

  async function dismiss(groupId: string) {
    setBusy(groupId);
    try {
      await api(`/duplicates/${groupId}/dismiss`, { method: "POST" });
      toast.success("Duplicate dismissed");
      groups.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <p className="text-xs text-muted-foreground">
          Janus compares customers: the same email written differently, the same phone number
          (with or without +91 or 0), and the same or a very similar name at the same company or
          work email domain. Leads are not compared on their own; they move with their customer.
          {writable && " Keep one and the other's leads, chats, calls, notes, tasks and invoices move to it."}
        </p>
        <div className="flex shrink-0 items-center gap-2">
          <span className="text-[11px] text-muted-foreground">
            {scanning
              ? "Checking…"
              : scan.data?.scannedAt
                ? `Checked ${formatRelativeTime(scan.data.scannedAt)}`
                : "Not checked yet"}
          </span>
          <Button size="sm" variant="outline" disabled={scanning || !scan.data} onClick={scanNow}>
            <RefreshCw className={scanning ? "size-3.5 animate-spin" : "size-3.5"} /> Check now
          </Button>
        </div>
      </div>

      {groups.error && (
        <p role="alert" className="rounded-lg border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger">
          {groups.error}
        </p>
      )}

      {pending.length === 0 ? (
        <p className="py-8 text-center text-sm text-muted-foreground">
          {scan.data?.scannedAt || scanning
            ? "No duplicate customers found. Janus checks again when customers are added or changed."
            : "Janus has not checked your customers yet. It will within a few minutes, or press Check now."}
        </p>
      ) : (
        <div className="space-y-3">
          {pending.map((g) => (
            <div key={g.id} className="rounded-lg border border-border bg-surface p-4">
              <div className="flex items-center justify-between">
                <div>
                  <span className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                    {MATCH[g.matchField] ?? `Same ${g.matchField}`}
                  </span>
                  <p className="mt-0.5 text-sm font-semibold">{g.matchValue}</p>
                </div>
                <Badge variant="neutral">{g.entityIds.length} customers</Badge>
              </div>
              <div className="mt-3 flex flex-col gap-2">
                {(g.entities?.length ? g.entities : g.entityIds.map((id) => ({ id, name: `#${id}`, phone: null, email: null, company: null, leadCount: 0 }))).map((entity) => (
                  <div
                    key={entity.id}
                    className="flex items-center gap-3 rounded border border-border bg-surface-2 px-3 py-2"
                  >
                    <div className="min-w-0 flex-1">
                      <span className="text-xs font-medium">{entity.name}</span>
                      <div className="flex flex-wrap gap-2 text-[10px] text-muted-foreground">
                        {entity.phone && <span>{formatPhone(entity.phone)}</span>}
                        {entity.email && <span>{entity.email}</span>}
                        {entity.company && <span>{entity.company}</span>}
                        {entity.leadCount > 0 && (
                          <span>{entity.leadCount} lead{entity.leadCount === 1 ? "" : "s"}</span>
                        )}
                      </div>
                    </div>
                    {writable && (
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 shrink-0 px-2 text-[10px]"
                        disabled={busy === g.id}
                        onClick={() => merge(g.id, entity.id)}
                      >
                        <GitMerge className="size-3 mr-0.5" /> Keep this
                      </Button>
                    )}
                  </div>
                ))}
              </div>
              {writable && (
                <div className="mt-3 flex justify-end">
                  <Button
                    size="sm"
                    variant="ghost"
                    className="text-muted-foreground"
                    disabled={busy === g.id}
                    onClick={() => dismiss(g.id)}
                  >
                    <XCircle className="size-3.5" /> Not duplicates
                  </Button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
