"use client";

import { useState } from "react";
import Link from "next/link";
import { AlertTriangle, ArrowLeft, CheckCircle2, ListChecks, Loader2, Phone } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import type { QueueItem } from "@/lib/api/sequences-types";
import { PageHeader } from "@/components/shared/page-header";
import { EmptyState } from "@/components/shared/empty-state";
import { FilterChips } from "@/components/shared/stat-tile";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { KIND, formatWhen } from "@/components/crm/sequences/format";
import { formatPhone } from "@/lib/phone";

const OUTCOMES = [
  { value: "connected", label: "Spoke to them" },
  { value: "no_answer", label: "No answer" },
  { value: "call_back", label: "Call back later" },
  { value: "not_interested", label: "Not interested" },
] as const;

export default function SequenceQueuePage() {
  const session = useSession();
  const team = can(session, "leads:read_team") || can(session, "leads:read_all");
  const [scope, setScope] = useState<"mine" | "team">("mine");
  const queue = useApi<QueueItem[]>(`/sequences/queue${scope === "team" ? "?everyone=true" : ""}`);
  const items = queue.data ?? [];
  const overdue = items.filter((i) => i.overdue).length;

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        title="Calls & tasks from sequences"
        description="The calls and tasks your sequences have given you. Log what happened: the sequence carries on from there, and “Not interested” stops it."
        actions={<Button asChild variant="secondary"><Link href="/sequences"><ArrowLeft />Sequences</Link></Button>}
      />
      <div className="flex flex-col gap-3 px-4 pb-8 sm:px-6">
        {team && (
          <FilterChips<"mine" | "team">
            label="Whose"
            value={scope}
            onChange={setScope}
            options={[
              { value: "mine", label: "Mine" },
              { value: "team", label: "My team's" },
            ]}
          />
        )}
        {overdue > 0 && <p className="text-xs text-warning">{overdue} overdue</p>}
        {queue.error ? (
          <p className="border border-danger/30 bg-danger-muted p-3 text-[13px] text-danger">The list could not be loaded: {queue.error}</p>
        ) : queue.loading && !items.length ? (
          <div className="flex flex-col gap-2" aria-busy>{[0, 1].map((i) => <div key={i} className="h-24 animate-pulse border border-border bg-surface-2" />)}</div>
        ) : items.length === 0 ? (
          <EmptyState icon={ListChecks} title="Nothing to do from sequences" description="When a sequence reaches a call or task step, it appears here and in Activities." />
        ) : (
          <ul className="flex flex-col gap-2">
            {items.map((item) => <QueueCard key={item.activityId} item={item} showOwner={scope === "team"} onDone={queue.reload} />)}
          </ul>
        )}
      </div>
    </div>
  );
}

function QueueCard({ item, showOwner, onDone }: { item: QueueItem; showOwner: boolean; onDone: () => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const meta = KIND[item.kind];
  const Icon = meta.icon;

  async function log(outcome: string) {
    setBusy(outcome);
    setError(null);
    try {
      const result = await api<{ status: string }>(`/sequence-tasks/${item.activityId}/outcome`, { method: "POST", body: JSON.stringify({ outcome, note }) });
      setDone(result.status === "stopped" ? "Logged. The sequence stopped for them." : "Logged. The sequence carries on.");
      setTimeout(onDone, 1200);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <li className="flex flex-col gap-3 border border-border bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-3">
          <span className="inline-flex size-8 shrink-0 items-center justify-center border border-border bg-surface-2"><Icon className={`size-4 ${meta.tone}`} /></span>
          <div className="min-w-0">
            <p className="text-[14px] font-medium">{item.subject}</p>
            <p className="text-xs text-muted-foreground">
              <Link href={`/leads/${item.leadId}`} className="font-medium text-foreground hover:underline">{item.leadName}</Link>
              {item.company ? ` · ${item.company}` : ""} · <Link href={`/sequences/${item.sequenceId}`} className="hover:underline">{item.sequenceName}</Link>, step {item.stepNumber}
              {showOwner && item.assignedName ? ` · ${item.assignedName}` : ""}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {item.priority === "high" && <Badge variant="danger">High</Badge>}
          <Badge variant={item.overdue ? "warning" : "neutral"}>{item.overdue ? "Overdue · " : "Due "}{formatWhen(item.dueAt)}</Badge>
        </div>
      </div>
      {item.instructions && <p className="whitespace-pre-wrap border-l-2 border-border pl-3 text-[13px] text-muted-foreground">{item.instructions}</p>}
      {item.doNotContact && (
        <p className="flex items-center gap-1.5 text-xs text-danger"><AlertTriangle className="size-3.5" />Marked do not contact. Do not call.</p>
      )}
      {done ? (
        <p className="flex items-center gap-1.5 text-[13px] text-success" role="status"><CheckCircle2 className="size-4" />{done}</p>
      ) : (
        <div className="flex flex-col gap-2">
          {item.kind === "call" && item.phone && !item.doNotContact && (
            <Button asChild variant="secondary" className="w-fit">
              <a href={`tel:${item.phone}`}><Phone />Call {formatPhone(item.phone)}</a>
            </Button>
          )}
          <Textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} placeholder="What happened (optional)" maxLength={2000} aria-label="Note" />
          <div className="flex flex-wrap gap-2">
            {item.kind === "call" ? (
              OUTCOMES.map((o) => (
                <Button key={o.value} size="sm" variant={o.value === "not_interested" ? "destructive" : o.value === "connected" ? "default" : "secondary"} disabled={busy !== null} onClick={() => void log(o.value)}>
                  {busy === o.value && <Loader2 className="animate-spin" />}{o.label}
                </Button>
              ))
            ) : (
              <>
                <Button size="sm" disabled={busy !== null} onClick={() => void log("done")}>{busy === "done" && <Loader2 className="animate-spin" />}Mark done</Button>
                <Button size="sm" variant="destructive" disabled={busy !== null} onClick={() => void log("not_interested")}>{busy === "not_interested" && <Loader2 className="animate-spin" />}Not interested</Button>
              </>
            )}
          </div>
          {error && <p role="alert" className="text-xs text-danger">{error}</p>}
        </div>
      )}
    </li>
  );
}
