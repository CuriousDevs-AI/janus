"use client";

import * as React from "react";
import { PageHeader } from "@/components/shared/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useApi } from "@/lib/api/use-api";

type Area = "sign-in" | "sales" | "money" | "people" | "workflows" | "settings" | "support" | "other";
type AuditEvent = { id: string; at: string; area: Area; what: string; action: string; who: string | null; ip: string | null };

const areaLabels: Record<Area, string> = {
  "sign-in": "Sign-ins",
  sales: "Sales & CRM",
  money: "Finance",
  people: "People & Access",
  workflows: "Workflows",
  settings: "Settings",
  support: "Support",
  other: "Other",
};
const areaOptions: (Area | "all")[] = ["all", "sign-in", "sales", "money", "people", "workflows", "settings", "support"];
const when = (iso: string) => new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata" });

export default function ActivityPage() {
  const [area, setArea] = React.useState<Area | "all">("all");
  const [before, setBefore] = React.useState<string[]>([]);
  const cursor = before.at(-1);
  const events = useApi<AuditEvent[]>(`/audit/events?limit=50${area === "all" ? "" : `&area=${area}`}${cursor ? `&before=${cursor}` : ""}`);
  const rows = events.data ?? [];
  const people = [...new Set(rows.map((r) => r.who).filter(Boolean))].sort() as string[];
  const [person, setPerson] = React.useState("all");
  const visible = rows.filter((r) => person === "all" || r.who === person);
  const last = visible.at(-1);

  return (
    <div className="mx-auto flex max-w-[1000px] flex-col">
      <PageHeader title="Activity" description="What changed across the workspaces, with who did it and when." />
      <div className="flex flex-col gap-4 px-6 pb-10">
        <div className="flex flex-wrap gap-3 text-sm">
          <label className="flex items-center gap-2">Area
            <select aria-label="Area filter" className="h-8 rounded-md border border-input bg-surface px-2 text-xs" value={area} onChange={(e) => { setArea(e.target.value as Area | "all"); setBefore([]); }}>
              {areaOptions.map((a) => <option key={a} value={a}>{a === "all" ? "Everything" : areaLabels[a]}</option>)}
            </select>
          </label>
          <label className="flex items-center gap-2">Person
            <select aria-label="Person filter" className="h-8 rounded-md border border-input bg-surface px-2 text-xs" value={person} onChange={(e) => setPerson(e.target.value)}>
              <option value="all">Everyone</option>
              {people.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
          </label>
        </div>

        {events.loading ? <p className="text-sm text-muted-foreground">Loading activity…</p>
          : events.error ? <p role="alert" className="rounded-lg border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">{events.error}</p>
          : !visible.length ? <p className="rounded-lg border border-border bg-surface px-4 py-6 text-center text-sm text-muted-foreground">No activity recorded {area === "all" ? "yet" : "in this area yet"}.</p>
          : <div className="rounded-lg border border-border">
            <table className="hidden w-full text-sm sm:table">
              <thead><tr className="border-b border-border bg-surface-2 text-left text-[10px] uppercase tracking-wide text-muted-foreground"><th className="px-3 py-2.5">When</th><th className="px-3 py-2.5">Who</th><th className="px-3 py-2.5">What</th><th className="px-3 py-2.5">Area</th></tr></thead>
              <tbody>{visible.map((r) => <tr key={r.id} className="border-b border-border last:border-0">
                <td className="whitespace-nowrap px-3 py-2.5 text-xs text-muted-foreground">{when(r.at)}</td>
                <td className="px-3 py-2.5">{r.who ?? <span className="text-muted-foreground">Janus</span>}</td>
                <td className={`px-3 py-2.5${r.action === "auth.login_failed" ? " text-warning" : ""}`}>{r.what}</td>
                <td className="px-3 py-2.5"><Badge variant="neutral">{areaLabels[r.area] ?? "Other"}</Badge></td>
              </tr>)}</tbody>
            </table>
            <div className="flex flex-col gap-2 p-2 sm:hidden">{visible.map((r) => <div key={r.id} className="rounded-lg border border-border bg-surface p-3 text-sm">
              <div className="flex items-center justify-between gap-2"><span className="font-medium">{r.who ?? "Janus"}</span><span className="text-xs text-muted-foreground">{when(r.at)}</span></div>
              <p className={`mt-1${r.action === "auth.login_failed" ? " text-warning" : ""}`}>{r.what}</p>
              <div className="mt-1.5 text-xs text-muted-foreground"><Badge variant="neutral">{areaLabels[r.area] ?? "Other"}</Badge></div>
            </div>)}</div>
          </div>}

        <div className="flex gap-2">
          {before.length > 0 && <Button size="sm" variant="secondary" onClick={() => setBefore((list) => list.slice(0, -1))}>Newer</Button>}
          {rows.length === 50 && last && <Button size="sm" variant="secondary" onClick={() => setBefore((list) => [...list, last.id])}>Older</Button>}
        </div>
      </div>
    </div>
  );
}
