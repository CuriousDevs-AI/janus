"use client";

import * as React from "react";
import Link from "next/link";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { useFieldAccess } from "@/lib/field-access";
import { FieldLock } from "@/components/crm/field-lock";
import { Input } from "@/components/ui/input";
import type { CustomFieldDef, CustomFieldValue } from "@/lib/api/types";

type Entity = "lead" | "contact" | "deal";
const select = "h-8 w-full border border-input bg-surface px-2 text-sm text-foreground";

/**
 * The company's own fields on a lead, customer or deal (set up in CRM Management → Custom Fields),
 * filled in where the record is. Each saves on its own when it is changed; the server checks the
 * value against the field's type and choices.
 */
export function CustomFieldsCard({ entity, id, editable = true }: { entity: Entity; id: string; editable?: boolean }) {
  const session = useSession();
  const access = useFieldAccess();
  const defs = useApi<CustomFieldDef[]>(`/custom-fields/${entity}`);
  const values = useApi<CustomFieldValue[]>(`/custom-field-values/${entity}/${id}`);
  const fields = (defs.data ?? []).filter((d) => d.active).sort((a, b) => a.sortOrder - b.sortOrder);
  // The person's role hides custom fields: the server sends no values, and none are drawn.
  if (access.hidden("custom_fields")) return null;
  const locked = access.readOnly("custom_fields");
  if (!fields.length) {
    if (defs.loading || !can(session, "settings:manage")) return null;
    return <section className="border border-dashed border-border px-4 py-3 text-xs text-muted-foreground">
      Need to record something Janus does not ask for, such as fabric type or GST category? <Link href="/custom-fields" className="text-accent hover:underline">Add a custom field</Link>.
    </section>;
  }
  const byField = new Map((values.data ?? []).map((v) => [v.fieldDefId, v]));
  return <section className="border border-border bg-surface">
    <h3 className="flex items-center gap-1.5 border-b border-border px-4 py-2.5 text-sm font-semibold">More details{locked && <FieldLock label="Custom fields" />}</h3>
    <dl className="grid gap-x-4 gap-y-3 px-4 py-3 sm:grid-cols-2">
      {fields.map((field) => <Field key={`${field.id}:${shown(field, byField.get(field.id))}`} entity={entity} id={id} field={field} value={byField.get(field.id)} editable={editable && !locked && can(session, "leads:write")} onSaved={values.reload} />)}
    </dl>
  </section>;
}

function shown(field: CustomFieldDef, value?: CustomFieldValue): string {
  if (!value) return "";
  if (field.fieldType === "number") return value.valueNumber ?? "";
  if (field.fieldType === "date") return value.valueDate ?? "";
  return value.valueText ?? "";
}

function Field({ entity, id, field, value, editable, onSaved }: { entity: Entity; id: string; field: CustomFieldDef; value?: CustomFieldValue; editable: boolean; onSaved: () => void }) {
  const saved = shown(field, value);
  const [draft, setDraft] = React.useState(saved);
  const [busy, setBusy] = React.useState(false);

  async function save(next: string) {
    if (next === saved) return;
    setBusy(true);
    const body = field.fieldType === "number" ? { valueNumber: next.trim() || null }
      : field.fieldType === "date" ? { valueDate: next || null }
      : { valueText: next.trim() || null };
    try {
      await api(`/custom-field-values/${entity}/${id}/${field.id}`, { method: "PUT", body: JSON.stringify(body) });
      onSaved();
    } catch (error) {
      toast.error(message(error));
      setDraft(saved);
    } finally {
      setBusy(false);
    }
  }

  const label = <dt className="flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">{field.fieldName}{field.required && <span className="text-danger" aria-label="required">*</span>}{busy && <Loader2 className="size-3 animate-spin" aria-hidden />}</dt>;
  if (!editable) return <div>{label}<dd className="mt-0.5 text-sm">{saved || "—"}</dd></div>;
  const inputId = `cf-${field.id}`;
  let control: React.ReactNode;
  if (field.fieldType === "select") {
    control = <select id={inputId} className={select} value={draft} disabled={busy} onChange={(e) => { setDraft(e.target.value); void save(e.target.value); }}>
      <option value="">—</option>
      {field.options.map((o) => <option key={o} value={o}>{o}</option>)}
    </select>;
  } else if (field.fieldType === "multiselect") {
    const picked = draft.split(",").map((p) => p.trim()).filter(Boolean);
    control = <div className="flex flex-wrap gap-1.5" role="group" aria-label={field.fieldName}>
      {field.options.map((o) => {
        const on = picked.includes(o);
        return <button key={o} type="button" disabled={busy} aria-pressed={on}
          onClick={() => { const next = (on ? picked.filter((p) => p !== o) : [...picked, o]).join(", "); setDraft(next); void save(next); }}
          className={`border px-2 py-0.5 text-xs ${on ? "border-accent bg-accent-muted text-accent" : "border-border text-muted-foreground hover:bg-surface-2"}`}>{o}</button>;
      })}
    </div>;
  } else {
    const type = field.fieldType === "number" ? "number" : field.fieldType === "date" ? "date" : field.fieldType === "email" ? "email" : field.fieldType === "url" ? "url" : field.fieldType === "phone" ? "tel" : "text";
    control = <Input id={inputId} type={type} value={draft} disabled={busy} className="h-8"
      onChange={(e) => setDraft(e.target.value)}
      onBlur={() => void save(draft)}
      onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />;
  }
  return <div>{label}<dd className="mt-1">{control}</dd></div>;
}
