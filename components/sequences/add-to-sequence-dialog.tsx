"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { CheckCircle2, Loader2, Search, Workflow } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { Lead } from "@/lib/api/types";
import type { EnrollResult, SequenceListItem } from "@/lib/api/sequences-types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { KIND, SEQUENCE_STATUS, formatWhen } from "./format";

/**
 * Adds leads to a sequence and says exactly who went in and who was left out, and why.
 * From the Leads list it is given the chosen leads and asks which sequence; from a sequence's
 * People tab it is given the sequence and searches leads on the server (any number of them).
 */
export function AddToSequenceDialog({
  open,
  onOpenChange,
  leadIds,
  sequence,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  leadIds?: string[];
  sequence?: { id: string; name: string };
  onDone?: (result: EnrollResult) => void;
}) {
  const [chosenSequence, setChosenSequence] = useState<string | null>(sequence?.id ?? null);
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [picked, setPicked] = useState<Map<string, string>>(new Map());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<EnrollResult | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setDebounced(query.trim()), 250);
    return () => clearTimeout(t);
  }, [query]);

  const sequences = useApi<SequenceListItem[]>(open && !sequence ? "/sequences" : null);
  const live = (sequences.data ?? []).filter((s) => s.status === "active" || s.status === "paused");
  const leads = useApi<Lead[]>(open && sequence ? `/leads?limit=25${debounced ? `&q=${encodeURIComponent(debounced)}` : ""}` : null);

  const ids = useMemo(() => (sequence ? [...picked.keys()] : leadIds ?? []), [sequence, picked, leadIds]);
  const target = sequence?.id ?? chosenSequence;

  function close(next: boolean) {
    if (!next) {
      setResult(null);
      setError(null);
      setPicked(new Map());
      setQuery("");
      if (!sequence) setChosenSequence(null);
    }
    onOpenChange(next);
  }

  async function submit() {
    if (!target || !ids.length) return;
    setBusy(true);
    setError(null);
    try {
      const done = await api<EnrollResult>(`/sequences/${target}/enrollments`, { method: "POST", body: JSON.stringify({ leadIds: ids }) });
      setResult(done);
      onDone?.(done);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const reasons = useMemo(() => {
    const groups = new Map<string, { message: string; names: string[] }>();
    for (const s of result?.skipped ?? []) {
      const g = groups.get(s.reason) ?? { message: s.message, names: [] };
      g.names.push(s.name);
      groups.set(s.reason, g);
    }
    return [...groups.values()];
  }, [result]);

  const title = sequence ? `Add people to “${sequence.name}”` : `Add ${ids.length} lead${ids.length === 1 ? "" : "s"} to a sequence`;

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{result ? "Done" : title}</DialogTitle>
          {!result && (
            <DialogDescription>
              Janus checks each lead first: people marked do not contact, without the phone or email a step needs, without WhatsApp opt-in for a template, or already in the sequence are left out, with the reason.
            </DialogDescription>
          )}
        </DialogHeader>

        {result ? (
          <div className="flex flex-col gap-3 text-[13px]" role="status">
            <p className="flex items-center gap-2 font-medium">
              <CheckCircle2 className="size-4 text-success" />
              {result.added.length} added · {result.skipped.length} left out
            </p>
            {result.added.length > 0 && result.added[0].nextStepAt && (
              <p className="text-muted-foreground">First step: {formatWhen(result.added[0].nextStepAt)} (India time).</p>
            )}
            {reasons.length > 0 && (
              <ul className="flex flex-col gap-2 border border-border bg-surface-2 p-3">
                {reasons.map((g) => (
                  <li key={g.message}>
                    <p className="font-medium">
                      {g.names.length} · {g.message}
                    </p>
                    <p className="text-xs text-muted-foreground">{g.names.slice(0, 8).join(", ")}{g.names.length > 8 ? ` and ${g.names.length - 8} more` : ""}</p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : sequence ? (
          <div className="flex flex-col gap-2">
            <label className="relative">
              <span className="sr-only">Search leads</span>
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search by name, phone, email or company" className="pl-8" autoFocus />
            </label>
            <div className="max-h-72 overflow-y-auto border border-border">
              {leads.loading ? (
                <p className="flex items-center gap-2 p-3 text-xs text-muted-foreground"><Loader2 className="size-3.5 animate-spin" />Finding leads…</p>
              ) : leads.error ? (
                <p className="p-3 text-xs text-danger">{leads.error}</p>
              ) : (leads.data ?? []).length === 0 ? (
                <p className="p-3 text-xs text-muted-foreground">{debounced ? "No lead matches that." : "You have no leads yet."}</p>
              ) : (
                (leads.data ?? []).map((lead) => {
                  const checked = picked.has(lead.id);
                  return (
                    <label key={lead.id} className="flex cursor-pointer items-center gap-3 border-b border-border px-3 py-2 last:border-b-0 hover:bg-surface-2">
                      <Checkbox
                        checked={checked}
                        onCheckedChange={(value) =>
                          setPicked((current) => {
                            const next = new Map(current);
                            if (value) next.set(lead.id, lead.contactName);
                            else next.delete(lead.id);
                            return next;
                          })
                        }
                      />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[13px] font-medium">{lead.contactName || lead.phone || lead.email}</span>
                        <span className="block truncate text-xs text-muted-foreground">{[lead.company, lead.phone, lead.email].filter(Boolean).join(" · ")}</span>
                      </span>
                    </label>
                  );
                })
              )}
            </div>
            <p className="text-xs text-muted-foreground">{picked.size} chosen{picked.size > 0 ? `: ${[...picked.values()].slice(0, 4).join(", ")}${picked.size > 4 ? "…" : ""}` : ""}</p>
          </div>
        ) : (
          <div className="flex max-h-80 flex-col overflow-y-auto border border-border">
            {sequences.loading ? (
              <p className="flex items-center gap-2 p-3 text-xs text-muted-foreground"><Loader2 className="size-3.5 animate-spin" />Loading sequences…</p>
            ) : sequences.error ? (
              <p className="p-3 text-xs text-danger">{sequences.error}</p>
            ) : live.length === 0 ? (
              <div className="flex flex-col items-start gap-2 p-4 text-[13px]">
                <p className="font-medium">No sequence is running yet.</p>
                <p className="text-xs text-muted-foreground">Build one and turn it on, then add these leads.</p>
                <Link href="/sequences" className="text-xs font-medium text-accent hover:underline">Go to Sequences</Link>
              </div>
            ) : (
              live.map((s) => (
                <label key={s.id} className="flex cursor-pointer items-start gap-3 border-b border-border px-3 py-2.5 last:border-b-0 hover:bg-surface-2">
                  <input type="radio" name="sequence" aria-label={s.name} className="mt-1 accent-[var(--accent)]" checked={chosenSequence === s.id} onChange={() => setChosenSequence(s.id)} />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2 text-[13px] font-medium">
                      <span className="truncate">{s.name}</span>
                      {s.status === "paused" && <Badge variant={SEQUENCE_STATUS.paused.tone}>Paused</Badge>}
                    </span>
                    <span className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                      {s.stepKinds.map((k, i) => {
                        const Icon = KIND[k].icon;
                        return <Icon key={i} className={`size-3.5 ${KIND[k].tone}`} aria-label={KIND[k].label} />;
                      })}
                      <span>{s.stepKinds.length} step{s.stepKinds.length === 1 ? "" : "s"} · {s.counts.active} running</span>
                    </span>
                  </span>
                </label>
              ))
            )}
          </div>
        )}

        {error && <p role="alert" className="text-xs text-danger">{error}</p>}
        <DialogFooter>
          {result ? (
            <Button onClick={() => close(false)}>Close</Button>
          ) : (
            <>
              <Button variant="secondary" onClick={() => close(false)}>Cancel</Button>
              <Button disabled={busy || !target || !ids.length} onClick={() => void submit()}>
                {busy ? <Loader2 className="animate-spin" /> : <Workflow />}
                {busy ? "Adding…" : `Add ${ids.length || ""} to sequence`.replace("  ", " ")}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
