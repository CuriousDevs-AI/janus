import type { Lead } from "@/lib/api/types";
import type { LostCategory } from "@/lib/crm/lost-reasons";

export type Row = { lead: Lead };

export type EditForm = {
  name: string;
  phone: string;
  email: string;
  company: string;
  requirement: string;
  stage: string;
  ownerId: string;
  lostCategory: LostCategory | "";
  lostReason: string;
};

export type OptionalColumn = "followUp" | "email" | "company" | "source" | "owner" | "created" | "score" | "crm";

/** The orders the server sorts the whole list by (GET /leads?sort=). */
export type SortKey = "newest" | "oldest" | "follow_up" | "last_activity" | "name" | "score";

export const optionalColumns: { key: OptionalColumn; label: string }[] = [
  { key: "crm", label: "CRM" },
  { key: "followUp", label: "Next follow-up" },
  { key: "email", label: "Email" },
  { key: "company", label: "Company" },
  { key: "source", label: "Source" },
  { key: "owner", label: "Assigned to" },
  { key: "score", label: "Score" },
  { key: "created", label: "Created" },
];
