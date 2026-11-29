"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, Loader2, Megaphone } from "lucide-react";
import { PageHeader } from "@/components/shared/page-header";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { usePortfolioApi, type PortfolioSummary } from "@/features/portfolio";

/** The company open now, as the Portfolio reads it for this person; undefined while it loads. Only
 * this company is read (company=current), not every company the person can see. */
function useCompany() {
  const session = useSession();
  const hasPortfolio = can(session, "portfolio:read");
  const summary = usePortfolioApi<PortfolioSummary>(hasPortfolio ? "/portfolio/summary?period=month&company=current" : null, { keepPrevious: true });
  return { company: summary.data?.companies.find((item) => item.current), loading: summary.loading, error: summary.error };
}

function Status({ loading, error, what }: { loading: boolean; error?: string; what: string }) {
  return loading ? <p className="text-sm text-muted-foreground">Reading your records…</p>
    : <p role="alert" className="text-sm text-danger">{error ? `${what} could not be read: ${error}` : `Your role does not include this company's ${what.toLowerCase()}.`}</p>;
}

/** Decisions waiting across the company: leave, claims, spend, credit notes, workflow runs and the rest. */
export function LiveApprovals() {
  const { company, loading, error } = useCompany();
  const waiting = company?.approvals.filter((item) => item.count > 0) ?? [];
  return <div className="mx-auto flex max-w-[1000px] flex-col pb-10">
    <PageHeader title="Approvals" description="Everything waiting for someone to decide, from every workspace. Open one to decide it where it was raised." />
    <div className="px-6">{loading || error ? <Status loading={loading} error={error} what="Approvals" />
      : !waiting.length ? <p className="rounded-lg border border-border bg-surface px-4 py-6 text-sm text-muted-foreground">Nothing is waiting for a decision.</p>
      : <ul className="divide-y divide-border rounded-lg border border-border bg-surface">{waiting.map((item) => <li key={item.kind}><Link href={item.to} className="flex items-center justify-between gap-3 px-4 py-3 text-sm hover:bg-surface-2"><span><span className="font-semibold tabular-nums">{item.count}</span> {(item.count === 1 ? item.one : item.label).toLowerCase()}</span><ArrowRight className="size-4 text-muted-foreground" aria-hidden /></Link></li>)}</ul>}
    </div>
  </div>;
}

type Announcement = { id: string; title: string | null; body: string; author: { name: string }; createdAt: string };
type Need = { kind: string; count: number; text: string; severity: "high" | "medium" | "low"; ask: string };
const when = (iso: string) => new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata" });
const dot = (severity: string) => `mt-1.5 size-2 shrink-0 rounded-full ${severity === "high" ? "bg-danger" : severity === "medium" ? "bg-warning" : "bg-muted-foreground"}`;

/**
 * What needs this person: their own CRM work (a rep's own, a manager's team's), decisions waiting
 * for them, the company-wide items for those whose role covers the whole company, and the team's
 * announcements. Everyone gets a working page, whatever their role.
 */
export function LiveNotifications() {
  const session = useSession();
  const inCrm = session.permissions.includes("*") || session.permissions.some((p) => p === "leads:read_own" || p === "leads:read_all");
  const approvesQuotes = session.permissions.includes("*") || session.permissions.includes("quotes:approve");
  const mine = useApi<Need[]>(inCrm ? "/crm/analytics/needs-you" : null);
  const quotes = useApi<{ awaitingMyApproval: number }>(approvesQuotes ? "/quotes/summary" : null);
  const { company } = useCompany();
  const news = useApi<Announcement[]>("/team/announcements?after=0");
  const waiting = company?.approvals.filter((item) => item.count > 0) ?? [];
  const quoteWait = quotes.data?.awaitingMyApproval ?? 0;
  const needs = mine.data ?? [];
  return <div className="mx-auto flex max-w-[1000px] flex-col pb-10">
    <PageHeader title="Notifications" description="What needs you, what is waiting for your decision, and what the team announced. Choose what reaches you by email in My account." />
    <div className="flex flex-col gap-5 px-6">
      {inCrm && <section className="rounded-lg border border-border bg-surface p-4">
        <h2 className="text-sm font-semibold">Needs you</h2>
        {mine.loading && !mine.data ? <p className="mt-2 text-sm text-muted-foreground">Reading your leads and tasks…</p>
          : mine.error ? <p role="alert" className="mt-2 text-sm text-danger">{mine.error}</p>
          : !needs.length ? <p className="mt-2 text-sm text-muted-foreground">Nothing is overdue or waiting on you. Well done.</p>
          : <ul className="mt-2 divide-y divide-border">{needs.map((item) => <li key={item.kind}><Link href={`/ai?workspace=crm-sales&ask=${encodeURIComponent(item.ask)}`} className="flex items-start justify-between gap-3 py-2 text-sm hover:text-accent"><span className="flex items-start gap-2"><span className={dot(item.severity)} aria-hidden />{item.text}</span><ArrowRight className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden /></Link></li>)}</ul>}
      </section>}
      {(waiting.length > 0 || quoteWait > 0) && <section className="rounded-lg border border-border bg-surface p-4">
        <h2 className="text-sm font-semibold">Waiting for your decision</h2>
        <ul className="mt-2 divide-y divide-border">
          {!company && quoteWait > 0 && <li><Link href="/quotes?workspace=crm-sales" className="flex items-center justify-between gap-3 py-2 text-sm hover:text-accent"><span>{quoteWait} {quoteWait === 1 ? "quote needs" : "quotes need"} your approval</span><ArrowRight className="size-4 text-muted-foreground" aria-hidden /></Link></li>}
          {waiting.map((item) => <li key={item.kind}><Link href={item.to} className="flex items-center justify-between gap-3 py-2 text-sm hover:text-accent"><span>{item.count} {(item.count === 1 ? item.one : item.label).toLowerCase()}</span><ArrowRight className="size-4 text-muted-foreground" aria-hidden /></Link></li>)}
        </ul>
      </section>}
      {company && company.attention.length > 0 && <section className="rounded-lg border border-border bg-surface p-4">
        <h2 className="text-sm font-semibold">Across the company</h2>
        <ul className="mt-2 divide-y divide-border">{company.attention.map((item, index) => <li key={index}><Link href={item.to} className="flex items-start justify-between gap-3 py-2 text-sm hover:text-accent"><span className="flex items-start gap-2"><span className={dot(item.severity)} aria-hidden />{item.text}</span><span className="flex shrink-0 items-center gap-1.5">{item.to.startsWith("/portfolio") && <span className="border border-border px-1.5 text-[10px] text-muted-foreground">Portfolio</span>}<ArrowRight className="mt-0.5 size-4 text-muted-foreground" aria-hidden /></span></Link></li>)}</ul>
      </section>}
      <section className="rounded-lg border border-border bg-surface p-4">
        <h2 className="flex items-center gap-2 text-sm font-semibold"><Megaphone className="size-4 text-accent" aria-hidden />Team announcements</h2>
        {news.loading ? <p className="mt-2 inline-flex items-center gap-2 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" /> Loading…</p>
          : news.error ? <p role="alert" className="mt-2 text-sm text-danger">{news.error}</p>
          : !(news.data ?? []).length ? <p className="mt-2 text-sm text-muted-foreground">No announcements yet. They are posted in Team Chat&apos;s announcements channel.</p>
          : <ul className="mt-2 divide-y divide-border">{news.data!.map((item) => <li key={item.id} className="py-2.5 text-sm"><p className="font-medium">{item.title || item.body.slice(0, 80)}</p>{item.title && <p className="mt-0.5 text-muted-foreground">{item.body}</p>}<p className="mt-1 text-xs text-muted-foreground">{item.author.name} · {when(item.createdAt)}</p></li>)}</ul>}
      </section>
    </div>
  </div>;
}
