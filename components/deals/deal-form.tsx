"use client";
import { useState } from "react";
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
import { Label } from "@/components/ui/label";
import { LostReasonFields } from "@/components/crm/lost-reason-fields";
import { FieldLock } from "@/components/crm/field-lock";
import { useFieldAccess } from "@/lib/field-access";
import type { LostCategory } from "@/lib/lost-reasons";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";

const DEAL_TYPES: { value: DealType; label: string }[] = [
  { value: "new", label: "New business" },
  { value: "renewal", label: "Renewal" },
  { value: "upsell", label: "Upsell" },
  { value: "cross_sell", label: "Cross-sell" },
];
const FORECAST: { value: string; label: string }[] = [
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
}: {
  deal?: Deal;
  leadId?: string;
  customerName?: string;
  onSaved: (deal: Deal) => void;
  /** The deal has line items, so its value comes from them and cannot be typed. */
  amountFromItems?: boolean;
}) {
  const [stage, setStage] = useState<DealStage>(deal?.stage ?? "new");
  const [lostCategory, setLostCategory] = useState<LostCategory | "">(deal?.lostCategory ?? (deal?.lostReason ? "other" : ""));
  const [lostReason, setLostReason] = useState(deal?.lostReason ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const fields = useFieldAccess();
  // A saved deal's value the person's role hides or locks is left out of the save (unchanged).
  const valueHidden = Boolean(deal) && fields.hidden("amount");
  const valueLocked = Boolean(deal) && fields.readOnly("amount");
  return (
    <form
      onSubmit={async (event) => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        setBusy(true);
        setError("");
        try {
          const saved = await api<Deal>(
            deal ? `/deals/${deal.id}` : `/leads/${leadId}/deal`,
            {
              method: deal ? "PUT" : "POST",
              body: JSON.stringify({
                name: data.get("name"),
                ...(valueHidden || valueLocked ? {} : { amount: data.get("amount") }),
                stage,
                expectedCloseAt: data.get("expectedCloseAt") || null,
                lostCategory: stage === "lost" ? lostCategory || null : null,
                lostReason: stage === "lost" ? lostReason : "",
                ...(deal
                  ? {
                      version: deal.version,
                      dealType: data.get("dealType"),
                      nextStep: String(data.get("nextStep") ?? "").trim() || null,
                      forecastCategory: data.get("forecastCategory"),
                    }
                  : {}),
              }),
            },
          );
          onSaved(saved);
        } catch (error) {
          setError(message(error));
        } finally {
          setBusy(false);
        }
      }}
    >
      <fieldset disabled={busy} className="flex flex-col gap-4">
        <div className="space-y-1.5">
          <Label htmlFor="deal-name">Deal name</Label>
          <Input
            id="deal-name"
            name="name"
            required
            maxLength={200}
            defaultValue={deal?.name ?? customerName ?? ""}
          />
        </div>
        <div className="grid grid-cols-2 gap-3">
          {!valueHidden && <div className="space-y-1.5">
            <Label htmlFor="deal-amount" className="flex items-center gap-1">Value (₹){valueLocked && <FieldLock label="Deal value" />}</Label>
            <Input
              id="deal-amount"
              name="amount"
              type="number"
              min="0"
              max="999999999999.99"
              step="0.01"
              required={!valueLocked}
              disabled={valueLocked}
              readOnly={amountFromItems}
              aria-describedby={amountFromItems ? "deal-amount-note" : undefined}
              defaultValue={deal?.amount ? String(Number(deal.amount)) : ""}
              placeholder="0.00"
            />
            {amountFromItems && (
              <p id="deal-amount-note" className="text-xs text-muted-foreground">From the deal&apos;s pricing, before GST.</p>
            )}
          </div>}
          <div className="space-y-1.5">
            <Label htmlFor="deal-close">Expected close</Label>
            <Input
              id="deal-close"
              name="expectedCloseAt"
              type="date"
              defaultValue={deal?.expectedCloseAt ?? ""}
            />
          </div>
        </div>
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
        {deal && (
          <>
            <div className="space-y-1.5">
              <Label htmlFor="deal-next-step">Next step</Label>
              <Input
                id="deal-next-step"
                name="nextStep"
                maxLength={500}
                defaultValue={deal.nextStep ?? ""}
                placeholder="Send revised rates by Friday"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="deal-type">Type</Label>
                <select id="deal-type" name="dealType" defaultValue={deal.dealType ?? "new"} className={FIELD}>
                  {DEAL_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                </select>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="deal-forecast">Forecast</Label>
                <select
                  id="deal-forecast"
                  name="forecastCategory"
                  defaultValue={deal.forecastCategoryLocked ? deal.forecastCategory : "auto"}
                  className={FIELD}
                >
                  {FORECAST.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
                </select>
              </div>
            </div>
          </>
        )}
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
