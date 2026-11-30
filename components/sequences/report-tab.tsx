"use client";

import { useState } from "react";
import { BarChart3 } from "lucide-react";
import { useApi } from "@/lib/api/use-api";
import type { SequenceReport } from "@/lib/api/sequences-types";
import { EmptyState } from "@/components/shared/empty-state";
import { StatTile } from "@/components/shared/stat-tile";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { KIND, percent } from "./format";

export function ReportTab({ sequenceId }: { sequenceId: string }) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const params = new URLSearchParams();
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const report = useApi<SequenceReport>(`/sequences/${sequenceId}/report${params.size ? `?${params}` : ""}`);
  const data = report.data;
  const top = Math.max(1, ...(data?.stopReasons ?? []).map((r) => r.count));

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="r-from">Added from</Label>
          <Input id="r-from" type="date" value={from} onChange={(e) => setFrom(e.target.value)} className="w-40" />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="r-to">to</Label>
          <Input id="r-to" type="date" value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} className="w-40" />
        </div>
        {(from || to) && (
          <button type="button" className="pb-2 text-xs text-accent hover:underline" onClick={() => { setFrom(""); setTo(""); }}>All time</button>
        )}
        <p className="pb-2 text-xs text-muted-foreground">Days in India time. Counts are for the people you can see.</p>
      </div>

      {report.error ? (
        <p className="border border-danger/30 bg-danger-muted p-3 text-[13px] text-danger">The report could not be loaded: {report.error}</p>
      ) : !data ? (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-5" aria-busy>{[0, 1, 2, 3, 4].map((i) => <div key={i} className="h-20 animate-pulse border border-border bg-surface-2" />)}</div>
      ) : data.counts.enrolled === 0 ? (
        <EmptyState icon={BarChart3} title="No one has been through this sequence yet" description={from || to ? "Nobody was added in these days." : "Numbers appear here once people are added and steps go out."} />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
            <StatTile label="Added" value={String(data.counts.enrolled)} />
            <StatTile label="Running" value={String(data.counts.active + data.counts.paused)} detail={data.counts.paused ? `${data.counts.paused} paused` : undefined} />
            <StatTile label="Finished" value={String(data.counts.completed)} />
            <StatTile label="Replied" value={String(data.counts.replied)} detail={`${percent(data.counts.replied, data.counts.enrolled)} reply rate`} />
            <StatTile label="Stopped" value={String(data.counts.stopped)} />
          </div>

          <section className="flex flex-col gap-2">
            <h2 className="text-[14px] font-semibold">Step by step</h2>
            <div className="overflow-x-auto border border-border">
              <table className="w-full min-w-[780px] text-[13px]">
                <thead className="bg-surface-2 text-left text-[11px] uppercase tracking-wide text-muted-foreground">
                  <tr>
                    <th className="px-3 py-2 font-medium">Step</th>
                    <th className="px-3 py-2 text-right font-medium">Reached</th>
                    <th className="px-3 py-2 text-right font-medium">Sent</th>
                    <th className="px-3 py-2 text-right font-medium">Delivered</th>
                    <th className="px-3 py-2 text-right font-medium">Read</th>
                    <th className="px-3 py-2 text-right font-medium">Opened</th>
                    <th className="px-3 py-2 text-right font-medium">Clicked</th>
                    <th className="px-3 py-2 text-right font-medium">Replied</th>
                    <th className="px-3 py-2 text-right font-medium">Failed</th>
                    <th className="px-3 py-2 text-right font-medium">Skipped</th>
                    <th className="px-3 py-2 text-right font-medium">Tasks done</th>
                  </tr>
                </thead>
                <tbody>
                  {data.steps.map((s) => {
                    const Icon = KIND[s.kind].icon;
                    const task = s.kind === "call" || s.kind === "task";
                    return (
                      <tr key={s.position} className="border-t border-border">
                        <td className="px-3 py-2"><span className="flex items-center gap-2"><Icon className={`size-3.5 ${KIND[s.kind].tone}`} />{s.label}</span></td>
                        <td className="px-3 py-2 text-right tabular-nums">{s.reached}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{task ? "—" : s.sent}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{task ? "—" : s.delivered}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{s.kind === "whatsapp" ? s.read : "—"}</td>
                        <td className="px-3 py-2 text-right tabular-nums">
                          {s.kind === "email" && s.tracked ? (
                            <span title={`${s.opened ?? 0} of ${s.tracked} tracked emails opened; ${s.openedLikelyHuman ?? 0} by a likely person (a mail app or browser), the rest may be automatic.`}>
                              {percent(s.opened ?? 0, s.tracked)}
                              <span className="block text-[11px] text-muted-foreground">{s.openedLikelyHuman ?? 0} likely a person</span>
                            </span>
                          ) : "—"}
                        </td>
                        <td className="px-3 py-2 text-right tabular-nums">
                          {s.kind === "email" && s.tracked ? (
                            <span title={`${s.clicked ?? 0} of ${s.tracked} tracked emails had a link clicked; ${s.clickedLikelyHuman ?? 0} by a likely person.`}>{percent(s.clicked ?? 0, s.tracked)}</span>
                          ) : "—"}
                        </td>
                        <td className="px-3 py-2 text-right tabular-nums">
                          {task ? "—" : s.replied}
                          {!task && s.sent > 0 && <span className="block text-[11px] text-muted-foreground">{percent(s.replied, s.sent)}</span>}
                        </td>
                        <td className="px-3 py-2 text-right tabular-nums">{s.failed}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{s.skipped}</td>
                        <td className="px-3 py-2 text-right tabular-nums">{task ? `${s.tasksDone} of ${s.tasksCreated}` : "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {data.steps.some((s) => s.kind === "email" && s.tracked) && (
              <p className="text-xs text-muted-foreground">
                Opened and clicked are shares of the emails sent with tracking. Some opens are not a person reading: Apple Mail Privacy Protection, Gmail&apos;s image proxy and security scanners load emails on their own, so &ldquo;likely a person&rdquo; counts only opens and clicks from a mail app or browser.
              </p>
            )}
            {data.olderVersions > 0 && <p className="text-xs text-muted-foreground">{data.olderVersions} of these people went through an earlier version; their steps are counted by position.</p>}
          </section>

          <div className="grid gap-4 md:grid-cols-2">
            <section className="flex flex-col gap-2">
              <h2 className="text-[14px] font-semibold">By channel</h2>
              {data.channels.length === 0 ? (
                <p className="text-xs text-muted-foreground">No messages have gone out yet.</p>
              ) : (
                <ul className="flex flex-col border border-border">
                  {data.channels.map((c) => (
                    <li key={c.channel} className="flex items-center justify-between border-b border-border px-3 py-2 text-[13px] last:border-b-0">
                      <span>{c.channel === "whatsapp" ? "WhatsApp" : "Email"}</span>
                      <span className="tabular-nums text-muted-foreground">{c.sent} sent · {c.replied} replied ({percent(c.replied, c.sent)}){c.failed ? ` · ${c.failed} failed` : ""}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
            <section className="flex flex-col gap-2">
              <h2 className="text-[14px] font-semibold">Why people stopped</h2>
              {data.stopReasons.length === 0 ? (
                <p className="text-xs text-muted-foreground">Nobody has stopped.</p>
              ) : (
                <ul className="flex flex-col gap-2">
                  {data.stopReasons.map((r) => (
                    <li key={r.reason} className="flex items-center gap-3 text-[13px]">
                      <span className="w-40 shrink-0 truncate">{r.label}</span>
                      <span className="h-3 flex-1 bg-surface-2"><span className="block h-3 bg-accent" style={{ width: `${(r.count / top) * 100}%` }} /></span>
                      <span className="w-8 text-right tabular-nums">{r.count}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
