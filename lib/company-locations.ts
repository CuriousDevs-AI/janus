"use client";

import { useMemo } from "react";
import { useApi } from "@/lib/api/use-api";

/** One office, warehouse or branch, as the server keeps it (GET /organization/locations). */
export interface LocationRecord {
  /** The company's own number for the location; it never changes and is never given again. */
  id: number;
  name: string;
  kind: "office" | "warehouse" | "branch";
  address: string;
  city: string;
  stateCode: string | null;
  state: string | null;
  pincode: string | null;
  gstin: string | null;
  primary: boolean;
  updatedAt: string;
}

/** What Operations shows and stocks against. */
export interface CompanyLocation { id: number; name: string; kind: string; address: string; gst: string }

export const LOCATIONS_PATH = "/organization/locations";
export const kindNames: Record<LocationRecord["kind"], string> = { office: "Office", warehouse: "Warehouse", branch: "Branch" };

export function locationAddress(item: LocationRecord) {
  return [item.address, item.city, item.state, item.pincode].filter(Boolean).join(", ");
}

/** The company's locations, primary first, read from the server and shared by every screen. */
export function useLocationRecords() {
  return useApi<LocationRecord[]>(LOCATIONS_PATH);
}

/** The company's locations for Operations' pickers and stock, by their fixed numbers. */
export function useCompanyLocations(): CompanyLocation[] {
  const { data } = useLocationRecords();
  return useMemo(() => (data ?? []).map((item) => ({ id: item.id, name: item.name, kind: kindNames[item.kind], address: locationAddress(item), gst: item.gstin ?? "" })), [data]);
}
