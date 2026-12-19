"use client";

import type { ReactNode } from "react";
import { useApi } from "@/lib/api/use-api";
import type { Contact, Deal, Lead } from "@/lib/api/types";
import type { PageLayout } from "@/lib/crm/custom-objects";
import type { FieldKey } from "@/lib/crm/field-access";
import type { BillingForm } from "@/components/crm/billing-fields";
import { followUpWords } from "@/components/crm/follow-up";
import { SourceBadge } from "@/components/shared/source-badge";
import { stageLabel } from "@/lib/crm/lead-stages";
import { dealStageMeta } from "@/lib/status-meta";
import { formatDate } from "@/lib/format";
import { formatCurrencyINR } from "@/lib/utils";
import { formatPhone } from "@/lib/phone";

/**
 * Where Janus's own fields sit on a lead, deal or customer page, from CRM Management → Page
 * Layouts. A built-in field ("bi:<key>") is in one of three places:
 * - home: its usual place on the page and in the edit form, as Janus has always drawn it;
 * - a layout section: drawn in that section beside the custom fields (and grouped under that
 *   section's name in the edit form);
 * - off: left off the page and its edit form (its value is kept as it is).
 * Until the layout loads, and when no layout is saved, every field is home: the page as it was.
 */
export type LayoutRecord = "lead" | "deal" | "customer";

export interface PageArrangement {
  /** The field is in its usual place. */
  home: (key: string) => boolean;
  /** The layout leaves the field off this page and its edit form. */
  off: (key: string) => boolean;
  /** Sections that hold built-in fields, in order, with those fields' keys in order. */
  placed: { title: string; keys: string[] }[];
}

const key = (ref: string) => (ref.startsWith("bi:") ? ref.slice(3) : null);

/** The page's arrangement; `null` (a form creating a record) keeps every field in its usual place. */
export function usePageArrangement(type: LayoutRecord | null): PageArrangement {
  const layout = useApi<PageLayout>(type ? `/page-layouts/${type}` : null);
  const data = layout.data;
  const off = new Set((data?.hidden ?? []).map((f) => key(f.ref)).filter((k): k is string => Boolean(k)));
  const placed = (data?.sections ?? [])
    .map((s) => ({ title: s.title, keys: s.fields.map((f) => key(f.ref)).filter((k): k is string => Boolean(k) && !off.has(k as string)) }))
    .filter((s) => s.keys.length > 0);
  const moved = new Set(placed.flatMap((s) => s.keys));
  return {
    home: (k) => !moved.has(k) && !off.has(k),
    off: (k) => off.has(k),
    placed,
  };
}

/**
 * An edit form's built-in fields that the layout moved into sections, grouped under each
 * section's name, in the layout's order. `controls` holds each field's whole form row (label and
 * input); a field without one (hidden by the person's role, or not on this form) is skipped.
 */
export function LayoutFormSections({ arrangement, controls }: {
  arrangement: PageArrangement;
  controls: Partial<Record<string, ReactNode>>;
}) {
  const groups = arrangement.placed
    .map((s) => ({ title: s.title, rows: s.keys.map((k) => ({ k, node: controls[k] })).filter((r) => Boolean(r.node)) }))
    .filter((g) => g.rows.length > 0);
  if (!groups.length) return null;
  return (
    <>
      {groups.map((g, i) => (
        <div key={`${i}:${g.title}`} className="flex flex-col gap-3 border-t border-border pt-3">
          <p className="text-xs font-semibold uppercase tracking-widest text-muted-foreground">{g.title}</p>
          {g.rows.map((r) => <div key={r.k}>{r.node}</div>)}
        </div>
      ))}
    </>
  );
}

/**
 * A built-in field as a page shows it in a layout section: its label, its value already drawn, and
 * the field-security key that hides or locks it for the person's role.
 */
export interface BuiltinValue {
  label: string;
  value: ReactNode;
  access?: FieldKey;
  /** What the lock's tooltip calls the field (defaults to the label). */
  lockLabel?: string;
}
export type BuiltinValues = Partial<Record<string, BuiltinValue>>;

const blank = (v: string | null | undefined) => (v && v.trim() ? v : null);

export function leadBuiltins(lead: Lead): BuiltinValues {
  return {
    name: { label: "Name", value: lead.contactName },
    stage: { label: "Stage", value: stageLabel(lead.stage) },
    phone: { label: "Phone", value: lead.phone ? <a href={`tel:${lead.phone.replace(/[^\d+]/g, "")}`} className="text-accent hover:underline">{formatPhone(lead.phone)}</a> : null, access: "phone", lockLabel: "Phone number" },
    email: { label: "Email", value: lead.email ? <a href={`mailto:${encodeURIComponent(lead.email)}`} className="break-all text-accent hover:underline">{lead.email}</a> : null, access: "email", lockLabel: "Email address" },
    company: { label: "Company", value: blank(lead.company) },
    source: { label: "Source", value: <SourceBadge source={lead.source} /> },
    owner: { label: "Owner", value: lead.ownerName ?? (lead.ownerId ? null : "Unassigned"), access: "owner" },
    next_follow_up: { label: "Next follow-up", value: lead.nextFollowUpOn ? followUpWords(lead.nextFollowUpOn) : "Not set" },
    campaign: { label: "Campaign", value: blank(lead.campaign) },
    requirement: { label: "Requirement", value: blank(lead.requirement) && <span className="whitespace-pre-wrap">{lead.requirement}</span> },
  };
}

const DEAL_TYPE_WORDS: Record<string, string> = { new: "New business", renewal: "Renewal", upsell: "Upsell", cross_sell: "Cross-sell" };
const FORECAST_WORDS: Record<string, string> = { pipeline: "Pipeline", best_case: "Best case", commit: "Commit", omitted: "Leave out", closed: "Closed" };

export function dealBuiltins(deal: Deal): BuiltinValues {
  return {
    name: { label: "Deal name", value: deal.name },
    stage: { label: "Stage", value: dealStageMeta[deal.stage]?.label ?? deal.stage },
    amount: { label: "Value (₹)", value: deal.amount != null ? formatCurrencyINR(Number(deal.amount)) : null, access: "amount", lockLabel: "Deal value" },
    expected_close: { label: "Expected close", value: deal.expectedCloseAt ? formatDate(deal.expectedCloseAt) : "Not set" },
    next_step: { label: "Next step", value: blank(deal.nextStep) },
    deal_type: { label: "Type", value: DEAL_TYPE_WORDS[deal.dealType ?? "new"] ?? deal.dealType },
    forecast: { label: "Forecast", value: deal.forecastCategory ? (FORECAST_WORDS[deal.forecastCategory] ?? deal.forecastCategory) : null },
    owner: { label: "Owner", value: deal.ownerName ?? "Unassigned", access: "owner" },
    requirement: { label: "Requirement", value: blank(deal.requirement) && <span className="whitespace-pre-wrap">{deal.requirement}</span> },
  };
}

export function customerBuiltins(c: Contact): BuiltinValues {
  return {
    name: { label: "Name", value: blank(c.name) },
    company: { label: "Company", value: blank(c.company) },
    phone: { label: "Phone", value: c.phone ? <a href={`tel:${c.phone}`} className="text-accent hover:underline">{formatPhone(c.phone)}</a> : null, access: "phone", lockLabel: "Phone number" },
    email: { label: "Email", value: c.email ? <a href={`mailto:${c.email}`} className="break-all text-accent hover:underline">{c.email}</a> : null, access: "email", lockLabel: "Email address" },
    gstin: { label: "GSTIN", value: c.gstin ? <span className="font-mono">{c.gstin}</span> : "Not provided", access: "gstin" },
    place_of_supply: { label: "Place of supply", value: c.placeOfSupply || "Not set", access: "address", lockLabel: "Address" },
    payment_terms: { label: "Payment terms", value: c.paymentTerms || "Not set" },
    credit_limit: { label: "Credit limit", value: c.creditLimit ? formatCurrencyINR(c.creditLimit) : "Not set" },
  };
}

/** A customer's billing fields: the layout's key and the billing form's. */
export const BILLING_KEYS: [string, keyof BillingForm][] = [
  ["gstin", "gstin"], ["place_of_supply", "placeOfSupply"], ["payment_terms", "paymentTerms"], ["credit_limit", "creditLimit"],
];

/** Only the named fields (a page whose edit form already shows the rest). */
export function pick(values: BuiltinValues, keys: string[]): BuiltinValues {
  return Object.fromEntries(keys.map((k) => [k, values[k]]));
}
