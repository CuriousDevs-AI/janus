"use client";

import { use, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, Archive, ArrowLeft, Copy, Loader2, Lock, MoreHorizontal, Pause, Play, Power, RefreshCw } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import type { SequenceDetail, SequenceOptions } from "@/lib/api/sequences-types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { StepsBuilder } from "@/components/crm/sequences/builder";
import { PeopleTab } from "@/components/crm/sequences/people-tab";
import { ReportTab } from "@/components/crm/sequences/report-tab";
import { SettingsPanel } from "@/components/crm/sequences/settings-panel";
import { SEQUENCE_STATUS } from "@/components/crm/sequences/format";

const TABS = ["steps", "people", "report", "settings"] as const;
type Tab = (typeof TABS)[number];

export default function SequencePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const search = useSearchParams();
  const session = useSession();
  const manages = can(session, "sequences:manage");
  const detail = useApi<SequenceDetail>(/^\d+$/.test(id) ? `/sequences/${id}` : null);
  const options = useApi<SequenceOptions>("/sequences/options");
  const [override, setOverride] = useState<SequenceDetail | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [archiving, setArchiving] = useState(false);
  const wanted = search.get("tab") as Tab | null;
  const tab: Tab = wanted && TABS.includes(wanted) ? wanted : "steps";
  const seq = override && detail.data && override.updatedAt >= detail.data.updatedAt ? override : detail.data;

  function changed(next: SequenceDetail) {
    setOverride(next);
    detail.reload();
  }

  async function move(action: "activate" | "pause" | "resume" | "archive") {
    if (!seq) return;
    setBusy(action);
    setError(null);
    try {
      changed(await api<SequenceDetail>(`/sequences/${seq.id}/${action}`, { method: "POST" }));
      setArchiving(false);
    } catch (e) {
      setError(message(e));
      setArchiving(false);
    } finally {
      setBusy(null);
    }
  }

  async function duplicate() {
    if (!seq) return;
    setBusy("duplicate");
    try {
      const copy = await api<SequenceDetail>(`/sequences/${seq.id}/duplicate`, { method: "POST" });
      router.push(`/sequences/${copy.id}`);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  }

  if (!/^\d+$/.test(id) || (detail.error && !seq)) {
    return (
      <div className="mx-auto flex max-w-xl flex-col items-start gap-3 p-6">
        <Link href="/sequences" className="flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft className="size-4" />Sequences</Link>
        <p className="text-[15px] font-medium">This sequence could not be opened.</p>
        <p className="text-[13px] text-muted-foreground">{detail.error ?? "It may have been removed, or it is private to someone else."}</p>
        {detail.error && <Button variant="secondary" onClick={detail.reload}><RefreshCw />Try again</Button>}
      </div>
    );
  }
  if (!seq || !options.data) {
    return (
      <div className="flex flex-col gap-3 p-6" aria-busy>
        <div className="h-8 w-64 animate-pulse bg-surface-2" />
        <div className="h-40 animate-pulse border border-border bg-surface-2" />
        {options.error && <p className="text-xs text-danger">{options.error}</p>}
      </div>
    );
  }

  const status = SEQUENCE_STATUS[seq.status];
  const canActivate = seq.canEdit && (seq.status === "draft" || seq.status === "paused");
  const primary =
    seq.status === "draft" ? { action: "activate" as const, label: "Turn on", icon: Power } :
    seq.status === "active" ? { action: "pause" as const, label: "Pause", icon: Pause } :
    seq.status === "paused" ? { action: "resume" as const, label: "Resume", icon: Play } : null;
  const live = seq.counts.active + seq.counts.paused;

  return (
    <div className="flex min-h-full flex-col">
      <header className="flex flex-col gap-3 px-4 pb-3 pt-5 sm:px-6">
        <Link href="/sequences" className="flex w-fit items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft className="size-4" />Sequences</Link>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1 basis-60">
            <h1 className="flex flex-wrap items-center gap-2 text-[22px] font-semibold leading-7 tracking-[-0.015em]">
              <span className="break-words">{seq.name}</span>
              <Badge variant={status.tone}>{status.label}</Badge>
              {seq.visibility === "private" && <Badge variant="outline"><Lock className="size-3" />Private</Badge>}
            </h1>
            <p className="mt-1 text-[13px] text-muted-foreground">
              {seq.description || "No description."} · Version {seq.version}{seq.ownerName ? ` · ${seq.ownerName}` : ""}
            </p>
          </div>
          {seq.canEdit && (
            <div className="flex flex-wrap items-center gap-2">
              {primary && (
                <Button
                  onClick={() => void move(primary.action)}
                  disabled={busy !== null || (primary.action !== "pause" && seq.problems.length > 0 && canActivate)}
                  variant={primary.action === "pause" ? "secondary" : "default"}
                >
                  {busy === primary.action ? <Loader2 className="animate-spin" /> : <primary.icon />}
                  {primary.label}
                </Button>
              )}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="secondary" size="icon" aria-label="More actions"><MoreHorizontal /></Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => void duplicate()}><Copy className="size-3.5" />Make a copy</DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => setArchiving(true)} className="text-danger"><Archive className="size-3.5" />Archive</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
          {!seq.canEdit && seq.status === "archived" && (
            <Button variant="secondary" onClick={() => void duplicate()} disabled={busy !== null}><Copy />Make a copy</Button>
          )}
        </div>
        {error && <p role="alert" className="border border-danger/30 bg-danger-muted px-3 py-2 text-[13px] text-danger">{error}</p>}
        {seq.problems.length > 0 && seq.status !== "archived" && (
          <div className="flex flex-col gap-1 border border-warning/30 bg-warning-muted px-3 py-2 text-[13px] text-warning">
            <p className="flex items-center gap-1.5 font-medium"><AlertTriangle className="size-3.5" />{seq.status === "active" ? "Fix this so every step can go out:" : "Before this sequence can be turned on:"}</p>
            <ul className="list-disc pl-5">{seq.problems.map((p) => <li key={`${p.code}-${p.stepIndex}`}>{p.message}</li>)}</ul>
          </div>
        )}
        {!seq.canEdit && seq.status !== "archived" && (
          <p className="text-xs text-muted-foreground">You can add your leads to this sequence; only people who manage sequences can change its steps.</p>
        )}
      </header>

      <Tabs value={tab} onValueChange={(next) => router.replace(`/sequences/${seq.id}${next === "steps" ? "" : `?tab=${next}`}`, { scroll: false })} className="flex-1 gap-4 px-4 pb-6 sm:px-6">
        <TabsList>
          <TabsTrigger value="steps">Steps</TabsTrigger>
          <TabsTrigger value="people">People{seq.counts.enrolled ? ` · ${seq.counts.enrolled}` : ""}</TabsTrigger>
          <TabsTrigger value="report">Report</TabsTrigger>
          <TabsTrigger value="settings">Settings</TabsTrigger>
        </TabsList>
        <TabsContent value="steps" className="mt-4">
          <StepsBuilder key={`${seq.id}-${seq.version}-${seq.updatedAt}`} seq={seq} options={options.data} onSaved={changed} />
        </TabsContent>
        <TabsContent value="people" className="mt-4">
          {tab === "people" && <PeopleTab seq={seq} onChanged={detail.reload} />}
        </TabsContent>
        <TabsContent value="report" className="mt-4">
          {tab === "report" && <ReportTab sequenceId={seq.id} />}
        </TabsContent>
        <TabsContent value="settings" className="mt-4">
          <SettingsPanel seq={seq} options={options.data} manages={manages} onSaved={changed} />
        </TabsContent>
      </Tabs>

      <Dialog open={archiving} onOpenChange={setArchiving}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>Archive “{seq.name}”?</DialogTitle>
            <DialogDescription>
              {live ? `${live} ${live === 1 ? "person is" : "people are"} in this sequence. Archiving stops it for them; nothing more is sent.` : "Nobody is in this sequence right now."} An archived sequence cannot be changed, but you can copy it.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="secondary" onClick={() => setArchiving(false)}>Cancel</Button>
            <Button variant="destructive" disabled={busy === "archive"} onClick={() => void move("archive")}>{busy === "archive" ? "Archiving…" : "Archive"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
