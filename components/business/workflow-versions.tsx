"use client";

import * as React from "react";
import { History, Loader2, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { triggerWords } from "@/components/business/workflow-trigger-form";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { when, type AutomationCatalog, type Workflow, type WorkflowVersion } from "@/lib/api/automations-types";

/** Every published version, newest first. Restoring one copies it into the draft; what runs only
 * changes when the draft is published. */
export function WorkflowVersions({ workflow, catalog, onRestored }: { workflow: Workflow; catalog?: AutomationCatalog | null; onRestored: (workflow: Workflow) => void }) {
  const versions = useApi<WorkflowVersion[]>(`/business/automations/${workflow.id}/versions`);
  const [restoring, setRestoring] = React.useState<WorkflowVersion | null>(null);
  const [busy, setBusy] = React.useState(false);
  const { reload } = versions;
  React.useEffect(() => { reload(); }, [workflow.liveVersion, reload]);

  const restore = async () => {
    if (!restoring) return;
    setBusy(true);
    try {
      const updated = await api<Workflow>(`/business/automations/${workflow.id}/versions/${restoring.version}/restore`, { method: "POST" });
      toast.success(`v${restoring.version} is in the draft. Publish it to make it live.`);
      setRestoring(null);
      onRestored(updated);
    } catch (error) { toast.error(message(error)); } finally { setBusy(false); }
  };

  if (versions.loading && !versions.data) return <p className="py-8 text-sm text-muted-foreground"><Loader2 className="mr-2 inline size-4 animate-spin" />Loading versions…</p>;
  if (versions.error) return <p role="alert" className="border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger">Versions could not be loaded: {versions.error}</p>;
  const rows = versions.data ?? [];
  return <section aria-label="Versions" className="grid gap-3">
    <p className="text-sm text-muted-foreground">Each publish keeps a version. Runs keep the version they started with, and say which in Runs.{workflow.draftChanged ? " The draft has changes that are not live yet." : ""}</p>
    {!rows.length ? <div className="border border-dashed border-border px-4 py-10 text-center text-sm text-muted-foreground"><History className="mx-auto mb-2 size-5" aria-hidden />Not published yet. Publish the draft to make version 1.</div>
      : <ul className="divide-y divide-border border border-border bg-surface">{rows.map((row) => <li key={row.version} className="flex flex-wrap items-start gap-3 px-3 py-3 text-sm">
        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-center gap-2 font-medium">v{row.version}{row.live && <Badge variant="success">Live</Badge>}<span className="text-xs font-normal text-muted-foreground">{when(row.publishedAt)} by {row.publishedBy.name || "someone"}</span></p>
          <p className="mt-0.5 text-xs text-muted-foreground">{triggerWords(row.trigger, catalog)} · {row.steps} step{row.steps === 1 ? "" : "s"} · runs as {row.runAs.name}{row.requiresApproval ? " · each run needs approval" : ""}</p>
          {row.changeNote && <p className="mt-1 text-xs">“{row.changeNote}”</p>}
        </div>
        <Button size="sm" variant="secondary" onClick={() => setRestoring(row)}><RotateCcw className="size-3.5" />Restore to draft</Button>
      </li>)}</ul>}
    <Dialog open={Boolean(restoring)} onOpenChange={(open) => { if (!open) setRestoring(null); }}>
      <DialogContent>
        <DialogHeader><DialogTitle>Restore v{restoring?.version} to the draft?</DialogTitle><DialogDescription>The draft&apos;s trigger and steps are replaced by v{restoring?.version}&apos;s. {workflow.liveVersion ? `v${workflow.liveVersion} keeps running until you publish.` : ""}</DialogDescription></DialogHeader>
        <DialogFooter><Button variant="secondary" onClick={() => setRestoring(null)}>Cancel</Button><Button disabled={busy} onClick={() => void restore()}>{busy && <Loader2 className="size-3.5 animate-spin" />}Restore to draft</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  </section>;
}
