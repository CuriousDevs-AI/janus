"use client";

import * as React from "react";
import { Loader2, X } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { inSentence, type CoField, type CoLink, type CoRecord, type CustomObject, type PageLayout } from "@/lib/custom-objects";

const selectClass = "h-8 w-full border border-input bg-surface px-2 text-sm text-foreground";

/** The object's fields grouped as its page layout says (the default is one "Details" section). */
export function useLayoutSections(obj: CustomObject | undefined) {
  const layout = useApi<PageLayout>(obj ? `/page-layouts/object-${obj.key}` : null);
  return React.useMemo(() => {
    if (!obj) return [];
    const byKey = new Map(obj.fields.map((f) => [f.key, f]));
    const sections = layout.data?.sections ?? [{ title: "Details", fields: obj.fields.map((f) => ({ ref: f.key, label: f.label, type: f.type, required: f.required })) }];
    return sections
      .map((s) => ({ title: s.title, fields: s.fields.map((f) => byKey.get(f.ref)).filter((f): f is CoField => Boolean(f)) }))
      .filter((s) => s.fields.length > 0);
  }, [obj, layout.data]);
}

type Draft = Record<string, unknown>;

/** Add or edit one record. The form follows the page layout; the server checks every value. */
export function RecordFormDialog({ obj, record, open, onOpenChange, onSaved, preset }: {
  obj: CustomObject;
  record?: CoRecord | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: (record: CoRecord) => void;
  /** Values to start a new record with (a lead, deal or customer it is added from). */
  preset?: { values: Draft; links: Record<string, CoLink> };
}) {
  const sections = useLayoutSections(obj);
  const [draft, setDraft] = React.useState<Draft>(() => record?.values ?? preset?.values ?? {});
  const [links, setLinks] = React.useState<Record<string, CoLink>>(() => record?.links ?? preset?.links ?? {});
  const [busy, setBusy] = React.useState(false);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    const values: Draft = {};
    for (const field of obj.fields) {
      const value = draft[field.key];
      values[field.key] = value === undefined ? null : value;
    }
    try {
      const saved = record
        ? await api<CoRecord>(`/custom-objects/${obj.key}/records/${record.id}`, { method: "PATCH", body: JSON.stringify({ values }) })
        : await api<CoRecord>(`/custom-objects/${obj.key}/records`, { method: "POST", body: JSON.stringify({ values }) });
      toast.success(record ? `${obj.name} saved` : `${obj.name} added`);
      onSaved(saved);
      onOpenChange(false);
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>{record ? `Edit ${inSentence(obj.name)}` : `New ${inSentence(obj.name)}`}</DialogTitle>
          <DialogDescription>Fields marked * are required.</DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-5" onSubmit={save}>
          {sections.map((section) => (
            <fieldset key={section.title} className="flex flex-col gap-3">
              {sections.length > 1 && <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{section.title}</legend>}
              <div className="grid gap-3 sm:grid-cols-2">
                {section.fields.map((field) => (
                  <div key={field.key} className={field.type === "longtext" || field.type === "multiselect" ? "flex flex-col gap-1.5 sm:col-span-2" : "flex flex-col gap-1.5"}>
                    {field.type !== "checkbox" && (
                      <Label htmlFor={`co-${field.key}`}>{field.label}{field.required && <span className="text-danger"> *</span>}</Label>
                    )}
                    <FieldInput
                      field={field}
                      value={draft[field.key]}
                      link={links[field.key]}
                      onChange={(value, link) => {
                        setDraft((d) => ({ ...d, [field.key]: value }));
                        if (field.type === "lookup") setLinks((l) => { const next = { ...l }; if (link) next[field.key] = link; else delete next[field.key]; return next; });
                      }}
                    />
                    {field.help && <p className="text-[11px] text-muted-foreground">{field.help}</p>}
                  </div>
                ))}
              </div>
            </fieldset>
          ))}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={busy}>{busy ? "Saving…" : "Save"}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** One field's input, by its type. */
export function FieldInput({ field, value, link, onChange }: {
  field: CoField;
  value: unknown;
  link?: CoLink;
  onChange: (value: unknown, link?: CoLink) => void;
}) {
  const id = `co-${field.key}`;
  const text = typeof value === "string" ? value : value === undefined || value === null ? "" : String(value);
  switch (field.type) {
    case "longtext":
      return <Textarea id={id} rows={3} value={text} onChange={(e) => onChange(e.target.value)} />;
    case "checkbox":
      return (
        <label className="flex items-center gap-2 pt-5 text-sm">
          <input id={id} type="checkbox" className="size-4 accent-[var(--accent)]" checked={value === true} onChange={(e) => onChange(e.target.checked)} />
          {field.label}{field.required && <span className="text-danger">*</span>}
        </label>
      );
    case "select":
      return (
        <select id={id} className={selectClass} value={text} onChange={(e) => onChange(e.target.value || null)}>
          <option value="">—</option>
          {(field.options ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      );
    case "multiselect": {
      const picked = Array.isArray(value) ? (value as string[]) : [];
      return (
        <div id={id} className="flex flex-wrap gap-1.5" role="group" aria-label={field.label}>
          {(field.options ?? []).map((o) => {
            const on = picked.includes(o);
            return (
              <button key={o} type="button" aria-pressed={on}
                onClick={() => onChange(on ? picked.filter((p) => p !== o) : [...picked, o])}
                className={`border px-2 py-0.5 text-xs ${on ? "border-accent bg-accent-muted text-accent" : "border-border text-muted-foreground hover:bg-surface-2"}`}>
                {o}
              </button>
            );
          })}
        </div>
      );
    }
    case "lookup":
      return <LookupPicker id={id} field={field} value={text} link={link} onChange={onChange} />;
    case "currency":
      return (
        <div className="flex items-center border border-input bg-surface">
          <span className="px-2 text-sm text-muted-foreground">₹</span>
          <Input id={id} inputMode="decimal" className="h-8 border-0" value={text} onChange={(e) => onChange(e.target.value)} />
        </div>
      );
    default: {
      const type = field.type === "number" ? "text" : field.type === "date" ? "date" : field.type === "email" ? "email" : field.type === "url" ? "url" : field.type === "phone" ? "tel" : "text";
      return <Input id={id} type={type} inputMode={field.type === "number" ? "decimal" : undefined} className="h-8" value={text} onChange={(e) => onChange(e.target.value)} />;
    }
  }
}

/** Search the leads, deals, customers or custom records this person may see, and pick one. */
function LookupPicker({ id, field, value, link, onChange }: {
  id: string;
  field: CoField;
  value: string;
  link?: CoLink;
  onChange: (value: unknown, link?: CoLink) => void;
}) {
  const target = field.lookup?.target ?? "lead";
  const [q, setQ] = React.useState("");
  const [results, setResults] = React.useState<{ id: string; label: string; detail: string }[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [open, setOpen] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    const params = new URLSearchParams({ target, q });
    if (target === "object" && field.lookup?.objectKey) params.set("object", field.lookup.objectKey);
    const timer = window.setTimeout(() => {
      setLoading(true);
      api<{ id: string; label: string; detail: string }[]>(`/custom-records/search?${params}`)
        .then(setResults)
        .catch(() => setResults([]))
        .finally(() => setLoading(false));
    }, 250);
    return () => window.clearTimeout(timer);
  }, [open, q, target, field.lookup?.objectKey]);

  if (value) {
    return (
      <div className="flex h-8 items-center justify-between gap-2 border border-input bg-surface px-2 text-sm">
        <span className="truncate">{link?.label ?? `#${value}`}</span>
        <button type="button" aria-label={`Clear ${field.label}`} className="text-muted-foreground hover:text-foreground" onClick={() => onChange(null)}>
          <X className="size-3.5" />
        </button>
      </div>
    );
  }
  const kind = target === "object" ? "records" : `${target}s`;
  return (
    <div className="relative">
      <Input id={id} className="h-8" placeholder={`Search ${kind} by name or phone`} value={q}
        onFocus={() => setOpen(true)}
        onBlur={() => window.setTimeout(() => setOpen(false), 150)}
        onChange={(e) => setQ(e.target.value)} />
      {open && (
        <div className="absolute z-50 mt-1 max-h-56 w-full overflow-y-auto border border-border bg-surface shadow-md">
          {loading && <p className="flex items-center gap-1.5 px-3 py-2 text-xs text-muted-foreground"><Loader2 className="size-3 animate-spin" />Searching…</p>}
          {!loading && results.length === 0 && <p className="px-3 py-2 text-xs text-muted-foreground">Nothing found among the {kind} you can see.</p>}
          {results.map((r) => (
            <button key={r.id} type="button" className="block w-full px-3 py-2 text-left text-sm hover:bg-surface-2"
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => {
                const type = target === "object" ? "record" : target;
                onChange(r.id, { type, id: r.id, label: r.label, visible: true, objectKey: field.lookup?.objectKey ?? null });
                setQ("");
                setOpen(false);
              }}>
              <span className="block truncate">{r.label}</span>
              {r.detail && <span className="block truncate text-[11px] text-muted-foreground">{r.detail}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
