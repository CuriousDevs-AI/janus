"use client";

import { markdownToPlain } from "@/lib/ai/markdown";
import * as React from "react";
import Link from "next/link";
import { Lock, ShieldCheck, ThumbsUp, TriangleAlert, Zap } from "lucide-react";
import { AiPageShell } from "@/components/ai/ai-shell";
import { useWorkspace } from "@/components/layout/workspace-context";
import { useSession } from "@/components/auth/session-provider";
import { CompanyKeyButton } from "@/components/ai/company-key-button";
import { useApi } from "@/lib/api/use-api";
import { can } from "@/lib/permissions";
import { Badge } from "@/components/ui/badge";
import type { PortfolioAsked } from "@/features/portfolio";
import type { SavedTurn } from "@/components/ai/saved-chat";
import { formatNumber } from "@/lib/format";

type Feature = { feature: string; name: string; calls: number; failed: number; medianMs: number | null; slowestMs: number | null; helpful: number; notHelpful: number };
type Quality = { month: string; features: Feature[] };
/** One answer the viewer was given, from Janus Intelligence (Portfolio) or the CRM assistant. */
type Answer = { id: string; question: string; answer: string; where: string; cites: number; grounded: boolean; createdAt: string };

/** A CRM assistant turn: "rules" answers are worked out from the CRM's own figures; an AI answer
 *  is grounded when it lists the records it used. */
function fromCrm(turn: SavedTurn): Answer {
  const meta = turn.meta as { mode?: "rules" | "ai"; items?: unknown[] };
  const cites = Array.isArray(meta.items) ? meta.items.length : 0;
  const mode = meta.mode ?? "rules";
  // "I can't answer that…" is honest, but it is not an answer from the records.
  const declined = /^I can['’]t answer/i.test(turn.answer);
  return { id: `crm-${turn.id}`, question: turn.question, answer: turn.answer, where: mode === "ai" ? "CRM assistant · AI" : "CRM assistant · from your figures", cites, grounded: !declined && (mode === "rules" || cites > 0), createdAt: turn.createdAt };
}

const percent = (part: number, whole: number) => whole ? `${Math.round((part / whole) * 100)}%` : "—";
const ms = (value: number | null) => value === null ? "—" : value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(1)} s`;

/**
 * How the company's AI holds up, from what actually happened this month: for every AI feature, how
 * often it answered, how fast, and whether people found its answers helpful. Counts only: nobody's
 * questions are read here, since each person's chat is theirs alone. Below, the viewer's own model
 * answers, and whether each cites the records it was given. Everyone who uses AI opens it (the menu
 * is not gated); the company-wide part needs ai:manage, as /v1/ai/quality does on the server.
 */
export default function AIDashboardPage() {
  const { workspaceId } = useWorkspace();
  const session = useSession();
  const manage = can(session, "ai:manage");
  const quality = useApi<Quality>(manage ? "/ai/quality" : null);
  // Janus Intelligence answers are kept by the Portfolio, which the server opens to portfolio:read.
  const history = useApi<PortfolioAsked[]>(can(session, "portfolio:read") ? "/portfolio/intelligence/history" : null);
  const crmChat = useApi<SavedTurn[]>("/ai/chats/crm-sales");
  const features = quality.data?.features ?? [];
  const answers: Answer[] = [
    ...(history.data ?? []).map((item) => ({ id: `p-${item.id}`, question: item.question, answer: item.answer, where: item.model, cites: item.sources.length, grounded: item.grounded, createdAt: item.createdAt })),
    ...(crmChat.data ?? []).map(fromCrm),
  ].sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt));
  const calls = features.reduce((sum, f) => sum + f.calls, 0);
  const failed = features.reduce((sum, f) => sum + f.failed, 0);
  const up = features.reduce((sum, f) => sum + f.helpful, 0);
  const down = features.reduce((sum, f) => sum + f.notHelpful, 0);
  const slowest = features.reduce<number | null>((worst, f) => f.slowestMs !== null && (worst === null || f.slowestMs > worst) ? f.slowestMs : worst, null);
  const grounded = answers.filter((item) => item.grounded).length;
  const assistant = workspaceId === "portfolio" ? "/portfolio?view=intelligence" : `/ai?workspace=${workspaceId}`;

  return (
    <AiPageShell page="dashboard" title="AI Dashboard"
      description={manage
        ? "How the company's AI holds up this month: for every AI feature, how often it answered, how fast, and whether people found its answers helpful. Counts only: nobody's questions are shown, as each chat is private to its asker."
        : "The AI answers you were given, and whether each one cites your records. Only you see them."}>
      {manage ? <>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <MetricCard label="Helpful" value={percent(up, up + down)} detail={up + down ? `${up} of ${up + down} answers rated helpful` : "From the Helpful? buttons on AI answers"} icon={ThumbsUp} tone={tone(up, up + down, 0.8, 0.6)} />
          <MetricCard label="Answered" value={percent(calls - failed, calls)} detail={calls ? `${calls - failed} of ${calls} AI calls succeeded` : "Once the AI is used"} icon={ShieldCheck} tone={tone(calls - failed, calls, 0.98, 0.9)} />
          <MetricCard label="Failed calls" value={calls ? String(failed) : "—"} detail={failed ? "Usually a key, limit or provider problem" : "None this month"} icon={TriangleAlert} tone={calls ? (failed ? "warning" : "success") : "neutral"} />
          <MetricCard label="Slowest replies" value={ms(slowest)} detail="1 in 20 replies took longer than this" icon={Zap} />
        </div>

        {quality.loading && !quality.data ? <p className="text-sm text-muted-foreground" role="status">Reading this month&apos;s AI…</p>
          : quality.error ? <p role="alert" className="text-sm text-danger">{quality.error}</p>
          : !features.length ? <div className="rounded-lg border border-dashed border-border bg-surface px-6 py-10 text-center">
            <h2 className="text-base font-semibold">No AI used this month yet</h2>
            <p className="mx-auto mt-2 max-w-md text-sm text-muted-foreground">With the company&apos;s key (<CompanyKeyButton className="text-accent hover:underline">set it up</CompanyKeyButton>), each AI feature is measured here as people use it.</p>
          </div>
          : <section className="overflow-x-auto rounded-lg border border-border bg-surface">
            <h2 className="border-b border-border px-4 py-3 text-sm font-semibold">By AI feature</h2>
            <table className="w-full min-w-[560px] text-sm">
              <thead><tr className="border-b border-border text-left text-[11px] uppercase tracking-wide text-muted-foreground"><th className="px-4 py-2 font-medium">Feature</th><th className="px-3 py-2 text-right font-medium">Calls</th><th className="px-3 py-2 text-right font-medium">Answered</th><th className="px-3 py-2 text-right font-medium">Typical reply</th><th className="px-3 py-2 text-right font-medium">Slowest</th><th className="px-4 py-2 text-right font-medium">Helpful</th></tr></thead>
              <tbody className="divide-y divide-border">{features.map((f) => <tr key={f.feature}>
                <td className="px-4 py-2.5 font-medium">{f.name}</td>
                <td className="px-3 py-2.5 text-right tabular-nums">{formatNumber(f.calls)}</td>
                <td className={`px-3 py-2.5 text-right tabular-nums ${f.failed ? "text-warning" : ""}`}>{percent(f.calls - f.failed, f.calls)}</td>
                <td className="px-3 py-2.5 text-right tabular-nums text-muted-foreground">{ms(f.medianMs)}</td>
                <td className="px-3 py-2.5 text-right tabular-nums text-muted-foreground">{ms(f.slowestMs)}</td>
                <td className="px-4 py-2.5 text-right tabular-nums">{f.helpful + f.notHelpful ? `${percent(f.helpful, f.helpful + f.notHelpful)} of ${f.helpful + f.notHelpful}` : <span className="text-muted-foreground">No ratings</span>}</td>
              </tr>)}</tbody>
            </table>
          </section>}
      </> : <p className="flex items-start gap-2 rounded-lg border border-border bg-surface px-4 py-3 text-sm text-muted-foreground"><Lock className="mt-0.5 size-4 shrink-0" aria-hidden />The company-wide AI measures are for whoever manages the company&apos;s AI. Below are your own answers.</p>}

      <section className="rounded-lg border border-border bg-surface">
        <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-border px-4 py-3">
          <h2 className="text-sm font-semibold">Your answers</h2>
          <span className="text-xs text-muted-foreground">{answers.length ? `${percent(grounded, answers.length)} cite your records (${grounded} of ${answers.length})` : "Only you see these"}</span>
        </div>
        {(history.loading || crmChat.loading) && !answers.length ? <p className="px-4 py-3 text-sm text-muted-foreground" role="status">Reading your answers…</p>
          : !answers.length ? <p className="px-4 py-4 text-sm text-muted-foreground">None yet. Ask in <Link href={assistant} className="text-accent hover:underline">Janus Intelligence</Link> or the <Link href="/ai?workspace=crm-sales" className="text-accent hover:underline">CRM assistant</Link>; each answer shows here with whether it cited your records.</p>
          : <ul className="divide-y divide-border">{answers.slice(0, 20).map((item) => <li key={item.id} className="flex flex-col gap-1 px-4 py-3 text-sm sm:flex-row sm:items-start sm:justify-between sm:gap-4">
            <div className="min-w-0"><p className="font-medium">{item.question}</p><p className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">{markdownToPlain(item.answer)}</p></div>
            <div className="flex shrink-0 flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
              <Badge variant={item.grounded ? "success" : "warning"}>{item.cites ? `Cites ${item.cites}` : item.grounded ? "From your figures" : "Cites nothing"}</Badge>
              <span>{item.where}</span>
            </div>
          </li>)}</ul>}
      </section>
    </AiPageShell>
  );
}

function tone(part: number, whole: number, good: number, fair: number): "success" | "warning" | "danger" | "neutral" {
  if (!whole) return "neutral";
  const share = part / whole;
  return share >= good ? "success" : share >= fair ? "warning" : "danger";
}

function MetricCard({ label, value, detail, icon: Icon, tone = "neutral" }: { label: string; value: string; detail: string; icon: React.ElementType; tone?: "success" | "warning" | "danger" | "neutral" }) {
  return (
    <div className="rounded-lg border border-border bg-surface p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</span>
        <span className={`flex size-7 items-center justify-center rounded-md ${tone === "success" ? "bg-success-muted text-success" : tone === "warning" ? "bg-warning-muted text-warning" : tone === "danger" ? "bg-danger-muted text-danger" : "bg-surface-2 text-muted-foreground"}`}>
          <Icon className="size-3.5" />
        </span>
      </div>
      <p className="mt-2 text-2xl font-semibold tabular-nums">{value}</p>
      <p className="mt-1 text-xs text-muted-foreground">{detail}</p>
    </div>
  );
}
