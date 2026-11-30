"use client";
import { useApi } from "@/lib/api/use-api";

/**
 * Field access on CRM records, set per role in Business → People & Access → Roles. The server
 * already removes hidden fields from what it sends and refuses changes to read-only ones; screens
 * read the same answer so a hidden field is not drawn at all and a read-only one shows locked.
 */
export type FieldKey = "amount" | "discount" | "phone" | "email" | "gstin" | "address" | "custom_fields" | "score" | "owner";
export type FieldAccessLevel = "edit" | "read" | "hidden";

export const FIELD_ACCESS_LABELS: Record<FieldAccessLevel, string> = { edit: "Edit", read: "Read only", hidden: "Hidden" };

export type FieldAccess = {
  access: (key: FieldKey) => FieldAccessLevel;
  hidden: (key: FieldKey) => boolean;
  readOnly: (key: FieldKey) => boolean;
};

/** The signed-in person's access to each field (Edit for all until loaded or when none is set). */
export function useFieldAccess(): FieldAccess {
  const { data } = useApi<{ fields: Partial<Record<FieldKey, FieldAccessLevel>> }>("/field-access/me");
  const access = (key: FieldKey): FieldAccessLevel => data?.fields?.[key] ?? "edit";
  return { access, hidden: (key) => access(key) === "hidden", readOnly: (key) => access(key) === "read" };
}
