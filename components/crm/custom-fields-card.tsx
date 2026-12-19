"use client";

import * as React from "react";
import Link from "next/link";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { useFieldAccess } from "@/lib/crm/field-access";
import { FieldLock } from "@/components/crm/field-lock";
import { Input } from "@/components/ui/input";
import type { CustomFieldDef, CustomFieldValue } from "@/lib/api/types";
import type { PageLayout } from "@/lib/crm/custom-objects";
import type { BuiltinValue, BuiltinValues } from "@/components/crm/layout-details";

type Entity = "lead" | "contact" | "deal";
const select = "h-8 w-full border border-input bg-surface px-2 text-sm text-foreground";

type Item = { kind: "custom"; field: CustomFieldDef } | { kind: "builtin"; key: string; value: BuiltinValue };

/**
 * The page's layout sections on a lead, customer or deal (CRM Management → Page Layouts): the
 * company's own fields (set up in CRM Management → Custom Fields), filled in where the record is,
 * and any of Janus's built-in fields the layout moved into a section (`builtins` gives their values
 * as the page draws them). Each custom field saves on its own when it is changed; the server checks
 * the value against the field's type and choices. Built-in fields are changed in the record's
 * edit form. With no layout saved this is one "More details" section of custom fields, as before.
 */
export function CustomFieldsCard({ entity, id, editable = true, builtins }: { entity: Entity; id: string; editable?: boolean; builtins?: BuiltinValues }) {
  const session = useSession();
  const access = useFieldAccess();
  const defs = useApi<CustomFieldDef[]>(`/custom-fields/${entity}`);
  const values = useApi<CustomFieldValue[]>(`/custom-field-values/${entity}/${id}`);
  const layout = useApi<PageLayout>(`/page-layouts/${entity === "contact" ? "customer" : entity}`);
  // The person's role hides custom fields: the server sends no values, and none are drawn.
  const customHidden = access.hidden("custom_fields");
  const fields = customHidden ? [] : (defs.data ?? []).filter((d) => d.active).sort((a, b) => a.sortOrder - b.sortOrder);
  const locked = access.readOnly("custom_fields");
  const byField = new Map((values.data ?? []).map((v) => [v.fieldDefId, v]));
  // Sections and order from CRM Management → Page Layouts; until a layout is saved (or while it
  // loads) this is one "More details" section in the fields' own order, as it always was.
  const byRef = new Map(fields.map((f) => [`cf:${f.id}`, f]));
  const item = (ref: string): Item | null => {
    if (ref.startsWith("bi:")) {
      const value = builtins?.[ref.slice(3)];
      // A built-in field the person's role hides is never drawn.
      return value && !(value.access && access.hidden(value.access)) ? { kind: "builtin", key: ref.slice(3), value } : null;
    }
    const field = byRef.get(ref);
    return field ? { kind: "custom", field } : null;
  };
  const sections = (layout.data?.sections ?? [{ title: "More details", fields: fields.map((f) => ({ ref: `cf:${f.id}` })) }])
    .map((s) => ({ title: s.title, items: s.fields.map((f) => item(f.ref)).filter((i): i is Item => Boolean(i)) }))
    .filter((s) => s.items.length > 0);
  const placed = new Set(sections.flatMap((s) => s.items.map((i) => (i.kind === "custom" ? i.field.id : null))));
  const rest: Item[] = fields.filter((f) => !placed.has(f.id)).map((field) => ({ kind: "custom", field }));
  if (rest.length) {
    if (sections.length) sections[sections.length - 1].items.push(...rest);
    else sections.push({ title: "More details", items: rest });
  }
  if (!sections.length) {
    if (customHidden || defs.loading || !can(session, "settings:manage")) return null;
    return <section className="border border-dashed border-border px-4 py-3 text-xs text-muted-foreground">
      Need to record something Janus does not ask for, such as fabric type or GST category? <Link href="/custom-fields" className="text-accent hover:underline">Add a custom field</Link>.
    </section>;
  }
  const writable = editable && !locked && can(session, "leads:write");
  return <div className="flex flex-col gap-4">
    {sections.map((section, si) => (
      <section key={`${si}:${section.title}`} className="border border-border bg-surface">
        <h3 className="flex items-center gap-1.5 border-b border-border px-4 py-2.5 text-sm font-semibold">{section.title}{locked && section.items.some((i) => i.kind === "custom") && <FieldLock label="Custom fields" />}</h3>
        <dl className="grid gap-x-4 gap-y-3 px-4 py-3 sm:grid-cols-2">
          {section.items.map((i) => i.kind === "custom"
            ? <Field key={`${i.field.id}:${shown(i.field, byField.get(i.field.id))}`} entity={entity} id={id} field={i.field} value={byField.get(i.field.id)} editable={writable} onSaved={values.reload} />
            : <Builtin key={`bi:${i.key}`} value={i.value} locked={Boolean(i.value.access && access.readOnly(i.value.access))} />)}
        </dl>
      </section>
    ))}
  </div>;
}

/** A built-in field in a layout section: read here, changed in the record's edit form. */
function Builtin({ value, locked }: { value: BuiltinValue; locked: boolean }) {
  return <div>
    <dt className="flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">{value.label}{locked && <FieldLock label={value.lockLabel ?? value.label} />}</dt>
    <dd className="mt-0.5 text-sm">{value.value ?? "—"}</dd>
  </div>;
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
