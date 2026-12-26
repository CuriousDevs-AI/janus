import { gstinState, gstStateName } from "@/lib/finance/gst";
import type { CustomerMaster } from "@/lib/stores/finance-store";

export interface Party { gstin?: string | null; state?: string | null }

/** The GST state a party is in, from its GSTIN, else its address; null when Janus does not know it. */
export const stateOf = (party: Party | null | undefined): string | null => gstinState(party?.gstin ?? "") ?? gstStateName(party?.state);

/** Whether a sale is inside one state (CGST and SGST) or not (IGST); null when either state is unknown, never a guess. */
export function isSameState(seller: string | null, buyer: string | null): boolean | null {
  return seller && buyer ? seller === buyer : null;
}

/** The Customer Master record for a name typed or copied onto a document; none when several fit. */
export function customerRecord(customers: CustomerMaster[], customer: string, company: string): CustomerMaster | undefined {
  const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();
  if (!company.trim() && !customer.trim()) return undefined;
  // With no company given, the name may be the company's own.
  const found = customers.filter((c) => (company.trim() ? same(c.company, company) : [c.contactName, c.name, c.company].some((name) => same(name, customer))));
  const named = found.filter((c) => same(c.contactName, customer));
  const [only, ...others] = named.length ? named : found;
  return others.length ? undefined : only;
}
