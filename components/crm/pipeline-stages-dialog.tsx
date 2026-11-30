"use client";

import { useEffect, useState } from "react";
import { ChevronDown, ChevronUp, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace } from "@/lib/api/types";
import type { AnalyticsPipeline } from "@/lib/api/analytics-types";
import { AVAILABLE_COLORS, DEFAULT_STAGES, toSlug, type PipelineStage } from "@/lib/hooks/use-pipeline-config";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";

const COLORS = [...AVAILABLE_COLORS, "bg-emerald-500", "bg-red-500"];
/** The server's rule for a stage key: a lowercase letter, then letters, digits, - or _. */
const KEY = /^[a-z][a-z0-9_-]{0,39}$/;

function keyFor(label: string, taken: Set<string>): string {
  let base = toSlug(label);
  if (!KEY.test(base)) base = `stage-${base}`.slice(0, 40);
  if (!KEY.test(base)) base = "stage";
  let key = base;
  for (let n = 2; taken.has(key); n += 1) key = `${base.slice(0, 36)}-${n}`;
  return key;
}

/**
 * The one editor for a CRM workspace's deal pipeline: rename, recolour, reorder, set the chance
 * of winning, choose the win stage, add and remove stages. The server (settings:manage) checks
 * every save and refuses to drop a stage that still holds deals.
 */
export function PipelineStagesDialog({ crmId, open, onOpenChange, onSaved }: {
  crmId: string; open: boolean; onOpenChange: (o: boolean) => void; onSaved?: () => void;
}) {
  const [ws, setWs] = useState<{ data?: CrmWorkspace; error?: string }>({});
  const pipeline = useApi<AnalyticsPipeline>(open && crmId ? `/crm/analytics/pipeline?crm_id=${crmId}` : null);
  const [stages, setStages] = useState<PipelineStage[] | null>(null);
  const [win, setWin] = useState("won");
  const [newLabel, setNewLabel] = useState("");
  const [saving, setSaving] = useState(false);

  // Start from what is saved now (not a remembered copy) each time the dialog opens.
  useEffect(() => {
    if (!open || !crmId) return;
    const controller = new AbortController();
    api<CrmWorkspace>(`/crm-workspaces/${crmId}`, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        const saved = data.pipelineStages?.length ? data.pipelineStages : DEFAULT_STAGES;
        setWs({ data });
        setStages(saved.map((s) => ({
          key: String(s.key), label: String(s.label), color: String(s.color), probability: Number(s.probability) || 0,
        })));
        setWin(data.winStage || "won");
      })
      .catch((e) => { if (!controller.signal.aborted) setWs({ error: message(e) }); });
    return () => { controller.abort(); setStages(null); setWs({}); setNewLabel(""); };
  }, [open, crmId]);

  const list = stages ?? [];
  const openDeals = new Map((pipeline.data?.stages ?? []).map((s) => [s.stage, s.deals]));
  const fixed = (key: string) => key === win || key === "lost";

  const update = (i: number, patch: Partial<PipelineStage>) =>
    setStages((p) => (p ?? []).map((s, j) => (j === i ? { ...s, ...patch } : s)));

  function move(i: number, dir: -1 | 1) {
    const j = i + dir;
    if (j < 0 || j >= list.length) return;
    const next = [...list];
    [next[i], next[j]] = [next[j], next[i]];
    setStages(next);
  }

  function remove(i: number) {
    const stage = list[i];
    const n = openDeals.get(stage.key) ?? 0;
    if (n > 0) { toast.error(`${n} open deal${n !== 1 ? "s are" : " is"} in ${stage.label}. Move them first.`); return; }
    setStages(list.filter((_, j) => j !== i));
  }

  function add() {
    const label = newLabel.trim();
    if (!label) return;
    const key = keyFor(label, new Set(list.map((s) => s.key)));
    // New stages go before the closing ones (the win stage and Lost).
    const at = list.findIndex((s) => fixed(s.key));
    const next = [...list];
    next.splice(at >= 0 ? at : next.length, 0, { key, label, color: "bg-slate-500", probability: 50 });
    setStages(next);
    setNewLabel("");
  }

  async function save() {
    setSaving(true);
    try {
      await api(`/crm-workspaces/${crmId}`, {
        method: "PATCH",
        body: JSON.stringify({
          pipelineStages: list.map((s) => ({ ...s, label: s.label.trim(), probability: Math.min(100, Math.max(0, Math.round(s.probability))) })),
          winStage: win,
        }),
      });
      toast.success("Pipeline stages saved");
      onSaved?.();
      onOpenChange(false);
    } catch (e) {
      toast.error(message(e));
    } finally {
      setSaving(false);
    }
  }

  const valid = list.length >= 2 && list.every((s) => s.label.trim()) && list.some((s) => s.key === win) && list.some((s) => s.key === "lost");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>Pipeline stages</DialogTitle>
          <DialogDescription>
            Rename, recolour, reorder, add or remove the stages deals move through
            {ws.data ? <> in <strong>{ws.data.name}</strong></> : null}. The win stage marks a deal as won. Changes apply to everyone.
          </DialogDescription>
        </DialogHeader>

        {ws.error ? (
          <p className="py-4 text-sm text-danger">{ws.error}</p>
        ) : stages === null ? (
          <div className="space-y-1.5">
            {Array.from({ length: 5 }).map((_, i) => <div key={i} className="h-11 animate-pulse border border-border bg-surface-2" />)}
          </div>
        ) : (
          <div className="space-y-1">
            {list.map((stage, i) => {
              const n = openDeals.get(stage.key);
              const closing = fixed(stage.key);
              return (
                <div key={stage.key} className="flex items-center gap-2 border border-border bg-surface px-2 py-1.5">
                  <div className="flex flex-col">
                    <button type="button" aria-label={`Move ${stage.label} up`} disabled={i === 0} onClick={() => move(i, -1)}
                      className="text-muted-foreground hover:text-foreground disabled:opacity-20"><ChevronUp className="size-3.5" /></button>
                    <button type="button" aria-label={`Move ${stage.label} down`} disabled={i === list.length - 1} onClick={() => move(i, 1)}
                      className="text-muted-foreground hover:text-foreground disabled:opacity-20"><ChevronDown className="size-3.5" /></button>
                  </div>
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <button type="button" aria-label={`Colour of ${stage.label}`} className={cn("size-5 shrink-0 ring-2 ring-transparent hover:ring-accent", stage.color)} />
                    </DropdownMenuTrigger>
                    <DropdownMenuContent className="grid grid-cols-7 gap-1 p-2">
                      {COLORS.map((c) => (
                        <button key={c} type="button" aria-label={c.replace("bg-", "").replace("-500", "")} onClick={() => update(i, { color: c })}
                          className={cn("size-6", c, c === stage.color && "ring-2 ring-accent ring-offset-1")} />
                      ))}
                    </DropdownMenuContent>
                  </DropdownMenu>
                  <div className="min-w-0 flex-1">
                    <Input value={stage.label} onChange={(e) => update(i, { label: e.target.value })} aria-label="Stage name" className="h-7 text-sm font-medium" />
                    <p className="mt-0.5 text-[10px] text-muted-foreground">
                      {stage.key === win ? "Win stage" : stage.key === "lost" ? "Lost stage" : n !== undefined ? `${n} open deal${n !== 1 ? "s" : ""}` : "No open deals"}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Input type="number" min={0} max={100} value={stage.probability} aria-label={`Chance of winning at ${stage.label}`}
                      onChange={(e) => update(i, { probability: Number(e.target.value) || 0 })} className="h-7 w-14 text-center text-xs" />
                    <span className="text-[10px] text-muted-foreground">%</span>
                  </div>
                  {stage.key !== "lost" && (
                    <label className="flex shrink-0 items-center gap-1 text-[10px] text-muted-foreground" title="Deals here count as won">
                      <input type="radio" name="win-stage" checked={win === stage.key} onChange={() => setWin(stage.key)} /> Win
                    </label>
                  )}
                  <Button type="button" variant="ghost" size="sm" className="size-7 shrink-0 p-0" aria-label={`Remove ${stage.label}`}
                    disabled={closing || list.length <= 2} onClick={() => remove(i)}>
                    <Trash2 className="size-3.5 text-danger" />
                  </Button>
                </div>
              );
            })}
          </div>
        )}

        {stages !== null && (
          <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); add(); }}>
            <div className="flex-1">
              <Label htmlFor="new-stage" className="text-xs">New stage</Label>
              <Input id="new-stage" value={newLabel} onChange={(e) => setNewLabel(e.target.value)} placeholder="e.g. Site visit" className="h-8" maxLength={60} />
            </div>
            <Button type="submit" size="sm" variant="secondary" disabled={!newLabel.trim()}><Plus className="size-3.5" /> Add</Button>
          </form>
        )}

        <DialogFooter className="gap-2 sm:justify-between">
          <Button type="button" variant="outline" disabled={stages === null}
            onClick={() => { setStages(DEFAULT_STAGES.map((s) => ({ ...s }))); setWin("won"); }}>Reset to default</Button>
          <div className="flex gap-2">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="button" disabled={saving || !valid} onClick={save}>{saving ? "Saving…" : "Save"}</Button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
