"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { GitMerge, XCircle, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api, apiPage, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { DuplicateGroup, DuplicateScan } from "@/lib/api/types";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { formatRelativeTime } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ListPager, useCursorPages } from "@/components/crm/list-paging";
import { formatPhone } from "@/lib/phone";

const MATCH: Record<string, string> = {
  email: "Same email",
  phone: "Same phone number",
  name_company: "Same name at the same company",
  similar_name: "Very similar name, same company or email domain",
};

const PER_PAGE = 25;

export function DuplicateDetector() {
  const session = useSession();
  const writable = can(session, "leads:write");
  const pages = useCursorPages("");
  const { after, prev } = pages;
  // The page shown stays until the next one arrives.
  const [list, setList] = useState<{ after: string; rows: DuplicateGroup[]; total: number | null; error?: string } | null>(null);
  const [version, setVersion] = useState(0);
  const reloadGroups = useCallback(() => setVersion((v) => v + 1), []);
  const top = useRef<HTMLDivElement>(null);
  const scan = useApi<DuplicateScan>("/duplicates/scan");
  const [busy, setBusy] = useState<string | null>(null);
  const scanning = scan.data?.scanning ?? false;

  // While a check waits or runs, look again every few seconds; show what it found once done.
  const { reload: reloadScan } = scan;
  useEffect(() => {
    if (!scanning) return;
    const timer = window.setInterval(reloadScan, 3000);
    return () => {
      window.clearInterval(timer);
      reloadGroups();
    };
  }, [scanning, reloadScan, reloadGroups]);

  useEffect(() => {
    const controller = new AbortController();
    apiPage<DuplicateGroup>(`/duplicates/contact?limit=${PER_PAGE}&after_id=${after}`, { signal: controller.signal })
      .then(({ rows, total }) => {
        if (controller.signal.aborted) return;
        // The last group on a later page was merged or dismissed: show the page before it.
        if (rows.length === 0 && after !== "0") prev();
        else setList({ after, rows, total });
      })
      .catch((e) => {
        if (!controller.signal.aborted) setList((shown) => ({ after, rows: shown?.rows ?? [], total: shown?.total ?? null, error: message(e) }));
      });
    return () => controller.abort();
  }, [after, version, prev]);

  function turn(go: () => void) {
    go();
    top.current?.scrollIntoView();
  }

  async function scanNow() {
    try {
      await api("/duplicates/scan", { method: "POST" });
      reloadScan();
    } catch (e) {
      toast.error(message(e));
    }
  }

  const rows = list?.rows ?? [];

  async function merge(groupId: string, winnerId: string) {
    setBusy(groupId);
    try {
      await api(`/duplicates/${groupId}/merge`, {
        method: "POST",
        body: JSON.stringify({ winnerId }),
      });
      toast.success("Records merged");
      reloadGroups();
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
      reloadGroups();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div ref={top} className="space-y-4">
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

      {list?.error && (
        <p role="alert" className="rounded-lg border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger">
          {list.error}
        </p>
      )}

      {!list ? (
        <p className="py-8 text-center text-sm text-muted-foreground">Loading…</p>
      ) : rows.length === 0 ? (
        !list.error && (
          <p className="py-8 text-center text-sm text-muted-foreground">
            {scan.data?.scannedAt || scanning
              ? "No duplicate customers found. Janus checks again when customers are added or changed."
              : "Janus has not checked your customers yet. It will within a few minutes, or press Check now."}
          </p>
        )
      ) : (
        <div className="space-y-3">
          {rows.map((g) => (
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
          <ListPager
            page={pages.page}
            perPage={PER_PAGE}
            shown={rows.length}
            total={list.total}
            noun={["group", "groups"]}
            onPrev={() => turn(prev)}
            onNext={() => turn(() => pages.next(rows[rows.length - 1].id))}
            nextDisabled={list.after !== after}
          />
        </div>
      )}
    </div>
  );
}
