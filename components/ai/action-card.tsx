"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight, Ban, Check, Clock, Loader2, Pencil, TriangleAlert, Undo2 } from "lucide-react";
import { APIError, api } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { companyDay, companyTimeToIso, companyTimeValue } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  afterDecision, canDecide, editedPayload, recordNoun, resultLine, startValues, viewOf,
  type ActionEditable, type ActionNeeds, type ActionOut, type FieldValue, type Reply,
} from "@/lib/ai/action-state";

/**
 * A change Janus has prepared and not made: what it is, Approve / Edit / Cancel. Nothing in the
 * CRM changes until the person approves; the server then makes it with their own permissions.
 * The card's rules (what each reply means) live in lib/ai/action-state.ts.
 */

/** ISO from the server → the datetime-local text, on the company's clock. */
const toInput = (field: ActionEditable, text: string) => {
  if (field.type !== "datetime") return text;
  const at = new Date(text);
  return Number.isNaN(at.getTime()) ? "" : `${companyDay(at)}T${companyTimeValue(at)}`;
};
/** datetime-local text (company clock) → an exact instant for the server. */
const toServer = (field: ActionEditable, text: string): FieldValue => {
  if (field.type !== "datetime") return text;
  const [day, time] = text.split("T");
  return day && time ? companyTimeToIso(day, time.slice(0, 5)) : null;
};

async function decide(id: number, decision: "approve" | "reject", payload?: Record<string, FieldValue>): Promise<Reply> {
  try {
    const body = decision === "approve" ? JSON.stringify(payload && Object.keys(payload).length ? { payload } : {}) : undefined;
    const action = await api<ActionOut>(decision === "approve" ? `/ai/actions/${id}/approve` : `/ai/actions/${id}/reject`, { method: "POST", body });
    return { ok: true, action };
  } catch (error) {
    if (error instanceof APIError) return { ok: false, status: error.status, code: error.code, message: error.message };
    return { ok: false, status: 0, message: "Could not reach Janus. Nothing was changed. Try again." };
  }
}

export function ActionCard({ action, onChange }: { action: ActionOut; onChange: (next: ActionOut) => void }) {
  const [now, setNow] = React.useState(() => Date.now());
  const view = viewOf(action, now);
  const open = canDecide(view);
  // A proposal turns into "Expired" by itself while the page stays open.
  React.useEffect(() => {
    if (!open) return;
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, [open]);

  const [editing, setEditing] = React.useState(false);
  const [busy, setBusy] = React.useState<"approve" | "reject" | null>(null);
  const [notice, setNotice] = React.useState<string>();
  const [values, setValues] = React.useState(() => startValues(action.editable, toInput));
  const titleId = React.useId();

  const run = async (decision: "approve" | "reject") => {
    if (busy || !open) return;
    setBusy(decision);
    setNotice(undefined);
    const payload = decision === "approve" && editing ? editedPayload(action.editable, values, toServer, toInput) : undefined;
    const outcome = afterDecision(action, decision, await decide(action.id, decision, payload));
    setBusy(null);
    setNotice(outcome.notice);
    if (outcome.keepEditing) setEditing(true);
    if (outcome.action !== action) onChange(outcome.action);
  };
  const stopEditing = () => { setEditing(false); setValues(startValues(action.editable, toInput)); };

  const finished = !open && view !== "working";
  return <section aria-labelledby={titleId} className={cn("mt-3 border border-border bg-surface text-sm", view === "expired" || view === "cancelled" ? "opacity-70" : "")}
    onKeyDown={(event) => { if (event.key === "Escape" && editing && !busy) { event.stopPropagation(); stopEditing(); } }}>
    <header className="flex items-start gap-2 border-b border-border px-3 py-2">
      <StatusIcon view={view} />
      <div className="min-w-0 flex-1">
        <p id={titleId} className="font-medium leading-snug">{action.summary}</p>
        <p className="text-[11px] text-muted-foreground">{view === "proposed" ? "Proposed by Janus · not saved yet" : action.source === "ai" ? "Proposed by the company's AI" : "Proposed by Janus rules"}</p>
      </div>
    </header>

    {editing && open ? <EditFields editable={action.editable} values={values} disabled={Boolean(busy)} onChange={(name, value) => setValues((current) => ({ ...current, [name]: value }))} />
      : action.fields.length > 0 && <dl className="grid grid-cols-[minmax(84px,auto)_1fr] gap-x-3 gap-y-1 px-3 py-2 text-[13px]">
        {action.fields.map((field) => <React.Fragment key={field.label}><dt className="text-muted-foreground">{field.label}</dt><dd className="min-w-0 break-words">{field.value}</dd></React.Fragment>)}
      </dl>}

    <div className="border-t border-border px-3 py-2" aria-live="polite">
      {open ? <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" disabled={Boolean(busy)} onClick={() => void run("approve")}>
          {busy === "approve" ? <Loader2 className="animate-spin" aria-hidden /> : <Check aria-hidden />}{busy === "approve" ? "Saving…" : editing ? "Approve with changes" : "Approve"}
        </Button>
        {action.editable.length > 0 && (editing
          ? <Button size="sm" variant="outline" disabled={Boolean(busy)} onClick={stopEditing}><Undo2 aria-hidden />Undo edits</Button>
          : <Button size="sm" variant="outline" disabled={Boolean(busy)} onClick={() => setEditing(true)}><Pencil aria-hidden />Edit</Button>)}
        <Button size="sm" variant="ghost" disabled={Boolean(busy)} onClick={() => void run("reject")}>
          {busy === "reject" ? <Loader2 className="animate-spin" aria-hidden /> : <Ban aria-hidden />}{busy === "reject" ? "Cancelling…" : "Cancel"}
        </Button>
        <span className="text-[11px] text-muted-foreground">{resultLine(action, view)}</span>
      </div>
        : <p className={cn("flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]", view === "failed" ? "text-danger" : view === "saved" ? "text-success" : "text-muted-foreground")}>
          <span>{resultLine(action, view)}</span>
          {view === "saved" && action.result?.href && <Link href={action.result.href} className="inline-flex items-center gap-1 font-medium text-accent hover:underline">
            Open {recordNoun(action.result.recordKind)}<ArrowRight className="size-3.5" aria-hidden />
          </Link>}
        </p>}
      {notice && !finished && <p className="mt-1.5 flex items-start gap-1.5 text-[12px] text-danger" role="alert"><TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden />{notice}</p>}
    </div>
  </section>;
}

function StatusIcon({ view }: { view: ReturnType<typeof viewOf> }) {
  const base = "mt-0.5 size-4 shrink-0";
  if (view === "saved") return <Check className={cn(base, "text-success")} aria-hidden />;
  if (view === "failed") return <TriangleAlert className={cn(base, "text-danger")} aria-hidden />;
  if (view === "cancelled") return <Ban className={cn(base, "text-muted-foreground")} aria-hidden />;
  if (view === "expired") return <Clock className={cn(base, "text-muted-foreground")} aria-hidden />;
  if (view === "working") return <Loader2 className={cn(base, "animate-spin text-accent")} aria-hidden />;
  return <Pencil className={cn(base, "text-accent")} aria-hidden />;
}

/** The editable fields as inputs: text, a time on the company's clock, a choice, a stage, a person. */
function EditFields({ editable, values, disabled, onChange }: { editable: ActionEditable[]; values: Record<string, string>; disabled: boolean; onChange: (name: string, value: string) => void }) {
  const needsPeople = editable.some((field) => field.type === "person" && !field.options?.length);
  const people = useApi<{ user_id: string | number; name: string; status?: string }[]>(needsPeople ? "/members/directory" : null);
  const base = React.useId();
  return <div className="grid gap-2.5 px-3 py-2.5 sm:grid-cols-2">
    {editable.map((field) => {
      const id = `${base}-${field.name}`;
      const value = values[field.name] ?? "";
      const options = field.options?.length ? field.options
        : field.type === "person" ? (people.data ?? []).filter((person) => person.status !== "disabled" && person.status !== "removed").map((person) => ({ value: person.user_id, label: person.name })) : [];
      const choice = field.type === "select" || field.type === "stage" || field.type === "person";
      return <div key={field.name} className={cn("flex min-w-0 flex-col gap-1", field.type === "text" && "sm:col-span-2")}>
        <label htmlFor={id} className="text-[11px] font-medium text-muted-foreground">{field.label}</label>
        {choice && options.length > 0
          ? <Select value={value || undefined} onValueChange={(next) => onChange(field.name, next)} disabled={disabled}>
            <SelectTrigger id={id} className="rounded-none"><SelectValue placeholder={field.type === "person" ? "Pick a person" : "Pick one"} /></SelectTrigger>
            <SelectContent className="rounded-none">{options.map((option) => <SelectItem key={String(option.value)} value={String(option.value)}>{option.label}</SelectItem>)}</SelectContent>
          </Select>
          : choice && field.type === "person" && people.loading
            ? <p id={id} className="flex h-8 items-center text-[12px] text-muted-foreground">Loading people…</p>
            : <Input id={id} type={field.type === "datetime" ? "datetime-local" : "text"} value={value} disabled={disabled} maxLength={field.type === "datetime" ? undefined : 500}
              onChange={(event) => onChange(field.name, event.target.value)} className="rounded-none" />}
      </div>;
    })}
  </div>;
}

/** "Which Sharma?": each chip asks again with the record picked. */
export function NeedsChoices({ needs, onAsk, disabled, showQuestion = true }: { needs: ActionNeeds; onAsk: (text: string) => void; disabled?: boolean; showQuestion?: boolean }) {
  if (!needs.choices.length) return null;
  return <div className="mt-3" role="group" aria-label={needs.question}>
    {showQuestion && <p className="mb-1.5 text-[13px] font-medium">{needs.question}</p>}
    <div className="flex flex-wrap gap-1.5">{needs.choices.map((choice) => <button key={choice.value + choice.label} type="button" disabled={disabled} onClick={() => onAsk(choice.value || choice.label)}
      className="border border-border bg-surface px-2.5 py-1 text-[12px] transition-colors hover:border-accent/40 hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40">{choice.label}</button>)}</div>
  </div>;
}
