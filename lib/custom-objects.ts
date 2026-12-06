import type { LucideIcon } from "lucide-react";
import { Box, Building2, CalendarDays, Car, ClipboardList, Factory, FileText, MapPin, Package, Star, Truck, Wrench } from "lucide-react";
import { formatDate, formatMoney, formatNumber } from "@/lib/format";

/** A company's own record types (CRM Management → Custom Objects) and their records. */
export type CoFieldType = "text" | "longtext" | "number" | "currency" | "date" | "select" | "multiselect" | "checkbox" | "phone" | "email" | "url" | "lookup";
export type CoAction = "view" | "create" | "edit" | "delete";
export type CoLookupTarget = "lead" | "deal" | "customer" | "object";

export interface CoField {
  key: string;
  label: string;
  type: CoFieldType;
  required: boolean;
  help?: string;
  options?: string[];
  lookup?: { target: CoLookupTarget; objectKey?: string | null };
}

export interface CustomObject {
  id: string;
  key: string;
  name: string;
  plural: string;
  icon: string;
  description: string;
  fields: CoField[];
  primaryField: string;
  /** What the signed-in person may do with this object's records. */
  access: CoAction[];
  /** Only for those who manage settings: role name → what that role may do. */
  roleAccess: Record<string, CoAction[]> | null;
  records: number | null;
  createdAt: string;
  updatedAt: string;
}

export interface CoLink { type: "lead" | "deal" | "customer" | "record"; id: string; label: string; visible: boolean; objectKey: string | null }

export interface CoRecord {
  id: string;
  objectKey: string;
  title: string;
  values: Record<string, unknown>;
  links: Record<string, CoLink>;
  /** Why the record needs someone to look at it, e.g. a required link whose record was deleted. */
  attention: string | null;
  createdBy: string | null;
  updatedBy: string | null;
  createdAt: string;
  updatedAt: string;
}

/** A record type an admin removed: hidden from everyone, its records kept until restored or deleted for good. */
export interface RemovedObject {
  key: string;
  name: string;
  plural: string;
  icon: string;
  description: string;
  records: number;
  removedAt: string;
  /** Other record types whose lookup fields point at this one; while any do, it cannot be deleted for good. */
  linkedBy: string[];
}

export interface CoRecordPage { items: CoRecord[]; total: number; page: number; size: number }

/** A field on a page layout: a custom field ("cf:<id>"), a built-in one ("bi:<key>", `builtin`) or a custom object's own (its key). */
export interface LayoutField { ref: string; label: string; type: string; required: boolean; builtin?: boolean }
export interface PageLayout {
  recordType: string;
  isDefault: boolean;
  sections: { title: string; fields: LayoutField[] }[];
  /** Built-in fields left in their usual place on the page (leads, deals and customers only). */
  standard?: LayoutField[];
  /** Built-in fields left off the page and its edit form. */
  hidden?: LayoutField[];
  updatedAt: string | null;
}

export interface RelatedGroup {
  objectKey: string;
  objectName: string;
  objectPlural: string;
  icon: string;
  fieldKey: string;
  fieldLabel: string;
  total: number;
  records: { id: string; title: string; updatedAt: string }[];
  canCreate: boolean;
}

export const CO_ICONS: Record<string, LucideIcon> = {
  box: Box,
  truck: Truck,
  wrench: Wrench,
  "map-pin": MapPin,
  clipboard: ClipboardList,
  calendar: CalendarDays,
  factory: Factory,
  file: FileText,
  package: Package,
  star: Star,
  building: Building2,
  car: Car,
};

export function coIcon(name: string): LucideIcon {
  return CO_ICONS[name] ?? Box;
}

export const CO_FIELD_TYPES: { value: CoFieldType; label: string }[] = [
  { value: "text", label: "Text" },
  { value: "longtext", label: "Long text" },
  { value: "number", label: "Number" },
  { value: "currency", label: "Amount (₹)" },
  { value: "date", label: "Date" },
  { value: "select", label: "Dropdown" },
  { value: "multiselect", label: "Multi-select" },
  { value: "checkbox", label: "Yes / no" },
  { value: "phone", label: "Phone" },
  { value: "email", label: "Email" },
  { value: "url", label: "Web address" },
  { value: "lookup", label: "Link to a record" },
];

export const LOOKUP_TARGETS: { value: CoLookupTarget; label: string }[] = [
  { value: "lead", label: "Lead" },
  { value: "deal", label: "Deal" },
  { value: "customer", label: "Customer" },
  { value: "object", label: "Another custom record" },
];

/** A field key from its name: "Visit date" → "visit_date". */
export function fieldKey(label: string, taken: string[]): string {
  let base = label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 36);
  if (!base || !/^[a-z]/.test(base)) base = `f_${base}`.replace(/_+$/, "").slice(0, 36) || "field";
  let key = base;
  for (let n = 2; taken.includes(key); n += 1) key = `${base}_${n}`;
  return key;
}

/** Where a linked record opens. */
export function linkHref(link: CoLink): string | null {
  if (!link.visible) return null;
  if (link.type === "lead") return `/leads/${link.id}?workspace=crm-sales`;
  if (link.type === "deal") return `/deals/${link.id}?workspace=crm-sales`;
  if (link.type === "customer") return `/customers/${link.id}?workspace=crm-sales`;
  return link.objectKey ? `/records/${link.objectKey}/${link.id}?workspace=crm-sales` : null;
}

/** A value as it reads on a page or in a list. */
export function shownValue(field: CoField, value: unknown, link?: CoLink): string {
  if (value === null || value === undefined || value === "") return "";
  switch (field.type) {
    case "currency": return formatMoney(String(value), { currency: "INR" });
    case "number": return formatNumber(String(value));
    case "date": return formatDate(String(value));
    case "checkbox": return value ? "Yes" : "No";
    case "multiselect": return Array.isArray(value) ? value.join(", ") : String(value);
    case "lookup": return link?.label ?? "";
    default: return String(value);
  }
}

/** A type's name as it reads inside a sentence ("New site visit", "No QA Site visits yet"): as
 * the admin typed it, with only a leading capital lowered, and an acronym ("QA", "PO") kept. */
export function inSentence(name: string): string {
  return /^[A-Z][A-Z0-9]/.test(name) ? name : name.charAt(0).toLowerCase() + name.slice(1);
}
