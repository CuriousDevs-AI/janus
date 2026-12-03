import type { Row, EditForm } from "./types";

export function blankEditForm(row: Row): EditForm {
  return {
    name: row.lead.contactName,
    phone: row.lead.phone || "",
    email: row.lead.email || "",
    company: row.lead.company,
    requirement: row.lead.requirement,
    stage: row.lead.stage,
    ownerId: row.lead.ownerId ?? "",
    lostCategory: row.lead.lostCategory ?? (row.lead.stage === "lost" ? "other" : ""),
    lostReason: row.lead.lostReason ?? "",
  };
}

export function leadBody(form: EditForm) {
  const { ownerId: _owner, lostCategory, lostReason, ...rest } = form;
  void _owner;
  return {
    ...rest,
    phone: form.phone.trim() || null,
    email: form.email.trim() || null,
    lostCategory: form.stage === "lost" ? lostCategory || null : null,
    lostReason: form.stage === "lost" ? lostReason : "",
  };
}
