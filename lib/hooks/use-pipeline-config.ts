"use client";

import { useState, useCallback, useMemo } from "react";
import { useApi } from "@/lib/api/use-api";
import { api, message } from "@/lib/api/client";
import { toast } from "sonner";

export interface PipelineStage {
  key: string;
  label: string;
  color: string;
  probability: number;
}

export interface PipelineConfig {
  stages: PipelineStage[];
}

const STAGE_COLORS = [
  "bg-slate-500", "bg-blue-500", "bg-cyan-500", "bg-indigo-500",
  "bg-amber-500", "bg-orange-500", "bg-purple-500", "bg-pink-500",
  "bg-teal-500", "bg-lime-500", "bg-fuchsia-500", "bg-sky-500",
];

const BAR_COLORS: Record<string, string> = {
  "bg-slate-500": "bg-slate-400", "bg-blue-500": "bg-blue-400",
  "bg-cyan-500": "bg-cyan-400", "bg-indigo-500": "bg-indigo-400",
  "bg-amber-500": "bg-amber-400", "bg-orange-500": "bg-orange-400",
  "bg-purple-500": "bg-purple-400", "bg-pink-500": "bg-pink-400",
  "bg-teal-500": "bg-teal-400", "bg-lime-500": "bg-lime-400",
  "bg-fuchsia-500": "bg-fuchsia-400", "bg-sky-500": "bg-sky-400",
  "bg-emerald-500": "bg-emerald-400", "bg-red-500": "bg-red-400",
};

export const DEFAULT_STAGES: PipelineStage[] = [
  { key: "new",         label: "New",         color: "bg-slate-500",   probability: 10 },
  { key: "qualified",   label: "Qualified",   color: "bg-cyan-500",    probability: 20 },
  { key: "demo",        label: "Demo",        color: "bg-indigo-500",  probability: 40 },
  { key: "proposal",    label: "Proposal",    color: "bg-amber-500",   probability: 60 },
  { key: "negotiation", label: "Negotiation", color: "bg-orange-500",  probability: 75 },
  { key: "approval",    label: "Approval",    color: "bg-purple-500",  probability: 90 },
  { key: "won",         label: "Won",         color: "bg-emerald-500", probability: 100 },
  { key: "lost",        label: "Lost",        color: "bg-red-500",     probability: 0 },
];

export function barColor(stageColor: string) {
  return BAR_COLORS[stageColor] ?? stageColor.replace("-500", "-400");
}

export const AVAILABLE_COLORS = STAGE_COLORS;

interface WorkspaceRow {
  id: string;
  isDefault: boolean;
  pipelineStages: PipelineStage[];
}

/**
 * The pipeline of a CRM workspace (the default one unless `crmId` is given). This is the one
 * source of stage names, order and probability: the board, deal pages and the forecast all read
 * the same list, and saving here is checked by the server.
 */
export function usePipelineConfig(enabled = true, crmId?: string | null) {
  const workspaces = useApi<WorkspaceRow[]>(enabled ? "/crm-workspaces" : null);
  const [saving, setSaving] = useState(false);

  const workspace = useMemo(() => {
    const rows = workspaces.data ?? [];
    return rows.find((w) => (crmId ? w.id === crmId : w.isDefault)) ?? rows[0];
  }, [workspaces.data, crmId]);

  const config: PipelineConfig = useMemo(
    () => (workspace?.pipelineStages?.length ? { stages: workspace.pipelineStages } : { stages: DEFAULT_STAGES }),
    [workspace],
  );

  const stages = config.stages;
  const openStages = stages.filter((s) => s.key !== "won" && s.key !== "lost");
  const stageMap = useMemo(() => new Map(stages.map((s) => [s.key, s])), [stages]);

  const save = useCallback(async (newStages: PipelineStage[]) => {
    if (!workspace) return;
    setSaving(true);
    try {
      await api(`/crm-workspaces/${workspace.id}`, {
        method: "PATCH",
        body: JSON.stringify({ pipelineStages: newStages }),
      });
      toast.success("Pipeline stages saved");
      workspaces.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setSaving(false);
    }
  }, [workspace, workspaces]);

  return {
    stages, openStages, stageMap, config, save, saving,
    /** The workspace whose pipeline this is (for the stage editor). */
    workspaceId: workspace?.id ?? null,
    loading: enabled && !workspaces.data && !workspaces.error,
    reload: workspaces.reload,
  };
}

export function toSlug(label: string): string {
  return label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "stage";
}
