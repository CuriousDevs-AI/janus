"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { can } from "@/lib/permissions";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { api, message } from "@/lib/api/client";
import type { Deal, DealType, Lead } from "@/lib/api/types";
import type { DealStage } from "@/lib/types";
import { dealStageOrder, dealStageMeta } from "@/lib/status-meta";
import { useSession } from "@/components/auth/session-provider";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput } from "@/components/shared/money-input";
import { Label } from "@/components/ui/label";
import { LostReasonFields } from "@/components/crm/lost-reason-fields";
import { FieldLock } from "@/components/crm/field-lock";
import { useFieldAccess } from "@/lib/crm/field-access";
import { LayoutFormSections, usePageArrangement } from "@/components/crm/layout-details";
import type { LostCategory } from "@/lib/crm/lost-reasons";
import { confirmWon } from "@/components/crm/deals/move-stage";
import { changedFields, keepDraft, readDraft, type DealDraft } from "@/lib/crm/deal-draft";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";

export const DEAL_TYPES: { value: DealType; label: string }[] = [
  { value: "new", label: "New business" },
  { value: "renewal", label: "Renewal" },
  { value: "upsell", label: "Upsell" },
  { value: "cross_sell", label: "Cross-sell" },
];
export const FORECAST: { value: string; label: string }[] = [
  { value: "auto", label: "From the stage" },
  { value: "pipeline", label: "Pipeline" },
  { value: "best_case", label: "Best case" },
  { value: "commit", label: "Commit" },
  { value: "omitted", label: "Leave out" },
];
const FIELD = "h-8 w-full rounded-md border border-input bg-surface-2 px-2 text-sm focus:ring-2 focus:ring-ring";

export function DealForm({
  deal,
  leadId,
  customerName,
  onSaved,
  amountFromItems = false,
  startStage,
}: {
  deal?: Deal;
  leadId?: string;
  customerName?: string;
  onSaved: (deal: Deal) => void;
  /** The deal has line items, so its value comes from them and cannot be typed. */
  amountFromItems?: boolean;
  /** The stage to open on when it is not the deal's own: Lost, to ask why before it is saved. */
  startStage?: DealStage;
}) {
  const userId = useSession().user.id;
  // What this person typed here earlier and did not save comes back (see lib/crm/deal-draft).
  const [draft, setDraft] = useState<DealDraft | null>(() => (deal ? readDraft(userId, deal.id, "form") : null));
  const [resets, setResets] = useState(0);
  const [edits, setEdits] = useState(0);
  const form = useRef<HTMLFormElement>(null);
  const saved = useRef(false);
  const savedCategory: LostCategory | "" = deal?.lostCategory ?? (deal?.lostReason ? "other" : "");
  const [stage, setStage] = useState<DealStage>(startStage ?? (draft?.stage as DealStage | undefined) ?? deal?.stage ?? "new");
  const [lostCategory, setLostCategory] = useState<LostCategory | "">((draft?.lostCategory as LostCategory | undefined) ?? savedCategory);
  const [lostReason, setLostReason] = useState(draft?.lostReason ?? deal?.lostReason ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const fields = useFieldAccess();
  // CRM Management → Page Layouts arranges a saved deal's form: fields moved into named sections
  // show under them; a field left off is not shown and not changed. A new deal keeps every field.
  const arrange = usePageArrangement(deal ? "deal" : null);
  const { home, off } = arrange;
  // A saved deal's value the person's role hides or locks is left out of the save (unchanged).
  const valueHidden = Boolean(deal) && (fields.hidden("amount") || off("amount"));
  const valueLocked = Boolean(deal) && fields.readOnly("amount");
  useEffect(() => {
    if (!deal || !form.current || saved.current) return;
    const typed = Object.fromEntries([...new FormData(form.current).entries()].map(([key, value]) => [key, String(value)]));
    const base: DealDraft = {
      name: deal.name,
      amount: deal.amount ?? "",
      expectedCloseAt: deal.expectedCloseAt ?? "",
      nextStep: deal.nextStep ?? "",
      dealType: deal.dealType ?? "new",
      forecastCategory: deal.forecastCategoryLocked ? deal.forecastCategory ?? "" : "auto",
      stage: deal.stage,
      lostCategory: savedCategory,
      lostReason: deal.lostReason ?? "",
    };
    // A value that comes from the pricing, or that this person may not change, is never a draft.
    if (amountFromItems || valueLocked) delete typed.amount;
    keepDraft(userId, deal.id, "form", changedFields(base, { ...typed, stage, ...(stage === "lost" ? { lostCategory, lostReason } : {}) }));
  }, [deal, userId, stage, lostCategory, lostReason, savedCategory, edits, resets, amountFromItems, valueLocked]);

  function discard() {
    if (!deal) return;
    keepDraft(userId, deal.id, "form", null);
    setDraft(null);
    setStage(deal.stage);
    setLostCategory(savedCategory);
    setLostReason(deal.lostReason ?? "");
    setResets((n) => n + 1);
  }

  const controls: Record<string, ReactNode> = {
    name: (
      <div className="space-y-1.5">
        <Label htmlFor="deal-name">Deal name</Label>
        <Input
          id="deal-name"
          name="name"
          required
          maxLength={200}
          defaultValue={draft?.name ?? deal?.name ?? customerName ?? ""}
        />
      </div>
    ),
    amount: !valueHidden && <div className="space-y-1.5">
      <Label htmlFor="deal-amount" className="flex items-center gap-1">Value (₹){valueLocked && <FieldLock label="Deal value" />}</Label>
      <MoneyInput
        id="deal-amount"
        name="amount"
        required={!valueLocked}
        disabled={valueLocked}
        readOnly={amountFromItems}
        aria-describedby={amountFromItems ? "deal-amount-note" : undefined}
        defaultValue={draft?.amount && !amountFromItems && !valueLocked ? draft.amount : deal?.amount ? String(Number(deal.amount)) : ""}
        placeholder="0.00"
      />
      {amountFromItems && (
        <p id="deal-amount-note" className="text-xs text-muted-foreground">From the deal&apos;s pricing, before GST.</p>
      )}
    </div>,
    expected_close: !off("expected_close") && (
      <div className="space-y-1.5">
        <Label htmlFor="deal-close">Expected close</Label>
        <Input
          id="deal-close"
          name="expectedCloseAt"
          type="date"
          defaultValue={draft?.expectedCloseAt ?? deal?.expectedCloseAt ?? ""}
        />
      </div>
    ),
    stage: (
      <div className="space-y-1.5">
        <Label htmlFor="deal-stage">Stage</Label>
        <select
          id="deal-stage"
          value={stage}
          onChange={(event) => setStage(event.target.value as DealStage)}
          className="h-8 w-full rounded-md border border-input bg-surface-2 px-2 text-sm focus:ring-2 focus:ring-ring"
        >
          {dealStageOrder.map((value) => (
            <option key={value} value={value}>
              {dealStageMeta[value].label}
            </option>
          ))}
        </select>
      </div>
    ),
    next_step: deal && !off("next_step") && (
      <div className="space-y-1.5">
        <Label htmlFor="deal-next-step">Next step</Label>
        <Input
          id="deal-next-step"
          name="nextStep"
          maxLength={500}
          defaultValue={draft?.nextStep ?? deal.nextStep ?? ""}
          placeholder="Send revised rates by Friday"
        />
      </div>
    ),
    deal_type: deal && !off("deal_type") && (
      <div className="space-y-1.5">
        <Label htmlFor="deal-type">Type</Label>
        <select id="deal-type" name="dealType" defaultValue={draft?.dealType ?? deal.dealType ?? "new"} className={FIELD}>
          {DEAL_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
        </select>
      </div>
    ),
    forecast: deal && !off("forecast") && (
      <div className="space-y-1.5">
        <Label htmlFor="deal-forecast">Forecast</Label>
        <select
          id="deal-forecast"
          name="forecastCategory"
          defaultValue={draft?.forecastCategory ?? (deal.forecastCategoryLocked ? deal.forecastCategory : "auto")}
          className={FIELD}
        >
          {FORECAST.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
        </select>
      </div>
    ),
  };
  return (
    <form
      key={resets}
      ref={form}
      onInput={() => setEdits((n) => n + 1)}
      onSubmit={async (event) => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        if (deal && stage === "won" && deal.stage !== "won" && !confirmWon(deal.name)) return;
        setBusy(true);
        setError("");
        try {
          const result = await api<Deal>(
            deal ? `/deals/${deal.id}` : `/leads/${leadId}/deal`,
            {
              method: deal ? "PUT" : "POST",
              body: JSON.stringify({
                name: data.get("name"),
                ...(valueHidden || valueLocked ? {} : { amount: data.get("amount") }),
                stage,
                // Left off the form by the layout: sent as it is, so it does not change.
                expectedCloseAt: off("expected_close") ? deal?.expectedCloseAt ?? null : data.get("expectedCloseAt") || null,
                lostCategory: stage === "lost" ? lostCategory || null : null,
                lostReason: stage === "lost" ? lostReason : "",
                ...(deal
                  ? {
                      version: deal.version,
                      // Not sent means unchanged.
                      ...(off("deal_type") ? {} : { dealType: data.get("dealType") }),
                      ...(off("next_step") ? {} : { nextStep: String(data.get("nextStep") ?? "").trim() || null }),
                      ...(off("forecast") ? {} : { forecastCategory: data.get("forecastCategory") }),
                    }
                  : {}),
              }),
            },
          );
          saved.current = true;
          if (deal) keepDraft(userId, deal.id, "form", null);
          onSaved(result);
        } catch (error) {
          setError(message(error));
        } finally {
          setBusy(false);
        }
      }}
    >
      <fieldset disabled={busy} className="flex flex-col gap-4">
        {draft && (
          <p role="status" className="flex flex-wrap items-center justify-between gap-2 border border-warning/40 bg-warning-muted px-3 py-2 text-xs">
            <span>You changed this deal earlier and did not save. Your changes are below.</span>
            <button type="button" onClick={discard} className="font-medium underline">Discard them</button>
          </p>
        )}
        {home("name") && controls.name}
        {(home("amount") || home("expected_close")) && <div className="grid grid-cols-2 gap-3">
          {home("amount") && controls.amount}
          {home("expected_close") && controls.expected_close}
        </div>}
        {home("stage") && controls.stage}
        {deal && (
          <>
            {home("next_step") && controls.next_step}
            {(home("deal_type") || home("forecast")) && <div className="grid grid-cols-2 gap-3">
              {home("deal_type") && controls.deal_type}
              {home("forecast") && controls.forecast}
            </div>}
          </>
        )}
        <LayoutFormSections arrangement={arrange} controls={controls} />
        {stage === "lost" && (
          <LostReasonFields
            id="deal-loss"
            category={lostCategory}
            note={lostReason}
            onChange={(category, note) => { setLostCategory(category); setLostReason(note); }}
          />
        )}
        {stage === "approval" && (
          <p className="text-xs text-muted-foreground">
            Tracks a pending decision. Moving this card does not approve a
            discount, refund or payment.
          </p>
        )}
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        )}
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : deal ? "Save deal" : "Create deal"}
        </Button>
      </fieldset>
    </form>
  );
}

export function LeadDeal({
  lead,
  customerName,
}: {
  lead: Lead;
  customerName: string;
}) {
  const [open, setOpen] = useState(false);
  const session = useSession();
  const router = useRouter();
  if (lead.dealId)
    return (
      <Button size="sm" asChild>
        <Link href={`/deals/${lead.dealId}`}>Open deal</Link>
      </Button>
    );
  if (!can(session, "leads:write")) return null;
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>
        Create deal
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Create deal</DialogTitle>
            <DialogDescription>
              Track this lead through your pipeline. Values are in INR.
            </DialogDescription>
          </DialogHeader>
          <DealForm
            leadId={lead.id}
            customerName={customerName}
            onSaved={(deal) => {
              setOpen(false);
              router.push(`/deals/${deal.id}`);
            }}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}
