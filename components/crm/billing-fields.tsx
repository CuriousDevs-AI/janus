"use client";

import { useState } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { GST_STATES, gstStateName, gstinProblem, gstinState } from "@/lib/finance/gst";
import type { FieldAccessLevel } from "@/lib/crm/field-access";
import { FieldLock } from "@/components/crm/field-lock";

/** A customer's billing profile as a form holds it: one per company, or an individual's own. */
export interface BillingForm {
  gstin: string;
  placeOfSupply: string;
  paymentTerms: string;
  creditLimit: string;
}

export function billingForm(from: { gstin: string | null; placeOfSupply: string | null; paymentTerms: string | null; creditLimit: number | null }): BillingForm {
  return {
    gstin: from.gstin ?? "",
    placeOfSupply: from.placeOfSupply ?? "",
    paymentTerms: from.paymentTerms ?? "",
    creditLimit: from.creditLimit != null ? String(from.creditLimit) : "",
  };
}

/** What is wrong with the billing details, field by field; empty when they can be saved. */
export function billingErrors(form: BillingForm, opts: { gstinAllowed?: boolean } = {}): Partial<Record<keyof BillingForm, string>> {
  const errors: Partial<Record<keyof BillingForm, string>> = {};
  const gstin = form.gstin.trim();
  if (gstin && opts.gstinAllowed === false) {
    errors.gstin = "A GSTIN belongs to a business. Add the company or trade name first, then the GSTIN.";
  } else {
    const problem = gstinProblem(gstin);
    if (problem) errors.gstin = problem;
  }
  if (form.placeOfSupply.trim() && !gstStateName(form.placeOfSupply)) {
    errors.placeOfSupply = `${form.placeOfSupply.trim()} is not a state or union territory. Choose the place of supply from the list.`;
  }
  const limit = form.creditLimit.trim();
  if (limit && !(Number.isFinite(Number(limit)) && Number(limit) >= 0 && Number.isInteger(Number(limit)))) {
    errors.creditLimit = "Credit limit is a whole amount in rupees, 0 or more.";
  }
  return errors;
}

/** The fields to send: only what changed, so saving a name never re-saves (or re-checks) GST. */
export function billingChanges(before: BillingForm, after: BillingForm): Record<string, string | number | null> {
  const out: Record<string, string | number | null> = {};
  if (after.gstin.trim().toUpperCase() !== before.gstin.trim().toUpperCase()) out.gstin = after.gstin.trim().toUpperCase() || null;
  if (after.placeOfSupply.trim() !== before.placeOfSupply.trim()) out.placeOfSupply = gstStateName(after.placeOfSupply) ?? (after.placeOfSupply.trim() || null);
  if (after.paymentTerms.trim() !== before.paymentTerms.trim()) out.paymentTerms = after.paymentTerms.trim() || null;
  if (after.creditLimit.trim() !== before.creditLimit.trim()) out.creditLimit = after.creditLimit.trim() ? Number(after.creditLimit) : null;
  return out;
}

const NONE = "__none__";

/**
 * GSTIN, place of supply (a state from the list), payment terms and credit limit, with each
 * problem said under its field. A valid GSTIN fills an empty place of supply with its state.
 */
export function BillingFields({
  idPrefix,
  value,
  onChange,
  errors,
  gstinHint,
  access,
  only,
}: {
  idPrefix: string;
  value: BillingForm;
  onChange: (next: BillingForm) => void;
  errors: Partial<Record<keyof BillingForm, string>>;
  gstinHint?: string;
  /** What the person's role may do with the GSTIN and the place of supply (Edit when left out). */
  access?: { gstin: FieldAccessLevel; placeOfSupply: FieldAccessLevel };
  /** Only these fields (a page layout can place each elsewhere in the form); all when left out. */
  only?: (keyof BillingForm)[];
}) {
  const shown = (key: keyof BillingForm) => !only || only.includes(key);
  const gstinAccess = shown("gstin") ? access?.gstin ?? "edit" : "hidden";
  const posAccess = shown("placeOfSupply") ? access?.placeOfSupply ?? "edit" : "hidden";
  const [touched, setTouched] = useState<Partial<Record<keyof BillingForm, boolean>>>({});
  const show = (key: keyof BillingForm) =>
    errors[key] && (touched[key] || (key === "gstin" && value.gstin.trim().length >= 15) || key === "placeOfSupply") ? errors[key] : undefined;
  const chosen = gstStateName(value.placeOfSupply);
  const unknown = value.placeOfSupply.trim() && !chosen ? value.placeOfSupply.trim() : null;

  function setGstin(raw: string) {
    const gstin = raw.toUpperCase().replace(/\s+/g, "");
    const next = { ...value, gstin };
    if (!gstinProblem(gstin) && gstin && !value.placeOfSupply.trim()) next.placeOfSupply = gstinState(gstin) ?? "";
    onChange(next);
  }

  const err = (key: keyof BillingForm) => {
    const text = show(key);
    return text ? <p id={`${idPrefix}-${key}-error`} role="alert" className="text-xs text-danger">{text}</p> : null;
  };

  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {gstinAccess !== "hidden" && <div className="space-y-1.5 sm:col-span-2">
        <Label htmlFor={`${idPrefix}-gstin`} className="flex items-center gap-1">GSTIN{gstinAccess === "read" && <FieldLock label="GSTIN" />}</Label>
        <Input
          id={`${idPrefix}-gstin`}
          placeholder="27AAPFU0939F1ZV"
          maxLength={15}
          className="font-mono uppercase"
          disabled={gstinAccess === "read"}
          value={value.gstin}
          aria-invalid={!!show("gstin")}
          aria-describedby={show("gstin") ? `${idPrefix}-gstin-error` : undefined}
          onChange={(e) => setGstin(e.target.value)}
          onBlur={() => setTouched((t) => ({ ...t, gstin: true }))}
        />
        {err("gstin") ?? (gstinHint ? <p className="text-xs text-muted-foreground">{gstinHint}</p> : null)}
      </div>}
      {posAccess !== "hidden" && <div className="space-y-1.5 sm:col-span-2">
        <Label htmlFor={`${idPrefix}-pos`} className="flex items-center gap-1">Place of supply{posAccess === "read" && <FieldLock label="Address" />}</Label>
        <Select
          disabled={posAccess === "read"}
          value={chosen ?? NONE}
          onValueChange={(v) => onChange({ ...value, placeOfSupply: v === NONE ? "" : v })}
        >
          <SelectTrigger id={`${idPrefix}-pos`} aria-invalid={!!show("placeOfSupply")}>
            <SelectValue placeholder="Choose a state" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>{unknown ? `“${unknown}” (not a state, choose one)` : "Not set"}</SelectItem>
            {[...GST_STATES].sort((a, b) => a.name.localeCompare(b.name)).map((s) => (
              <SelectItem key={s.code} value={s.name}>{s.name} ({s.code})</SelectItem>
            ))}
          </SelectContent>
        </Select>
        {err("placeOfSupply") ?? <p className="text-xs text-muted-foreground">The state the goods or services go to. It decides CGST + SGST or IGST on quotes.</p>}
      </div>}
      {shown("paymentTerms") && <div className="space-y-1.5">
        <Label htmlFor={`${idPrefix}-terms`}>Payment terms</Label>
        <Input id={`${idPrefix}-terms`} placeholder="e.g. 30 days" maxLength={30} value={value.paymentTerms} onChange={(e) => onChange({ ...value, paymentTerms: e.target.value })} />
      </div>}
      {shown("creditLimit") && <div className="space-y-1.5">
        <Label htmlFor={`${idPrefix}-limit`}>Credit limit (₹)</Label>
        <Input
          id={`${idPrefix}-limit`}
          type="number"
          inputMode="numeric"
          min={0}
          step={1}
          placeholder="500000"
          value={value.creditLimit}
          aria-invalid={!!show("creditLimit")}
          onChange={(e) => onChange({ ...value, creditLimit: e.target.value })}
          onBlur={() => setTouched((t) => ({ ...t, creditLimit: true }))}
        />
        {err("creditLimit")}
      </div>}
    </div>
  );
}
