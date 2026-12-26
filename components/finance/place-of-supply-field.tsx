"use client";

import { Label } from "@/components/ui/label";
import { useApi } from "@/lib/api/use-api";
import { useLocationRecords } from "@/lib/company/company-locations";
import { customerRecord, isSameState, stateOf, type Party } from "@/lib/finance/place-of-supply";
import { useFinanceStore } from "@/lib/stores/finance-store";

/**
 * Whether the customer is in the company's state, from what Janus has on both, and how it is known.
 * `party` is the customer's own CRM record, when there is one; otherwise Customer Master is searched by name.
 */
export function useSupply(customer: string, company: string, party?: Party | null) {
  const record = customerRecord(useFinanceStore((state) => state.customers), customer, company);
  // The registration is shown only to those who manage settings; everyone sees the main location.
  const profile = useApi<{ gstin: string | null; registration: { state?: string | null } | null }>("/organization/profile").data;
  const main = useLocationRecords().data?.find((location) => location.primary);
  const seller = stateOf({ gstin: profile?.gstin, state: profile?.registration?.state }) ?? stateOf(main);
  const buyer = stateOf(party) ?? stateOf(record);
  const why = seller && buyer ? `The customer is in ${buyer}, your company in ${seller}.` : !buyer ? "Janus does not have this customer's state, so choose it." : "Janus does not have your company's state, so choose it.";
  return { record, sameState: isSameState(seller, buyer), why };
}

/** Same state or another, with why it starts where it does; "Choose" when Janus does not know. */
export function PlaceOfSupplyField({ id, label = "Place of supply", value, why, onChange }: { id: string; label?: string; value: boolean | null; why: string; onChange: (sameState: boolean) => void }) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <select id={id} className="h-9 w-full rounded-md border border-input bg-surface px-3 text-sm" value={value === null ? "" : value ? "same" : "other"} onChange={(event) => onChange(event.target.value === "same")}>
        <option value="" disabled>Choose</option>
        <option value="same">Same state (CGST + SGST)</option>
        <option value="other">Other state (IGST)</option>
      </select>
      <p className="text-xs text-muted-foreground">{why}</p>
    </div>
  );
}
