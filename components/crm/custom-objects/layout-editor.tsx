"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowDown, ArrowUp, GripVertical, Plus, RotateCcw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { CustomObject, LayoutField, PageLayout } from "@/lib/custom-objects";

type Section = { uid: string; title: string; fields: LayoutField[] };
type Drag = { kind: "field"; ref: string } | { kind: "section"; uid: string } | null;

const TYPE_LABELS: Record<string, string> = {
  text: "Text", longtext: "Long text", number: "Number", currency: "Amount (₹)", date: "Date", select: "Dropdown",
  multiselect: "Multi-select", checkbox: "Yes / no", phone: "Phone", email: "Email", url: "Web address", lookup: "Link",
};
let seed = 0;
const uid = () => `s${(seed += 1)}`;

/** CRM Management → Page Layouts: drag fields into named sections, in order, per record type. */
export function PageLayoutEditor() {
  const session = useSession();
  const allowed = can(session, "settings:manage");
  const objects = useApi<CustomObject[]>(allowed ? "/custom-objects/manage" : null);
  const [type, setType] = React.useState("lead");
  if (!allowed) return <p className="py-8 text-sm text-muted-foreground">Only people who manage the company&apos;s settings can change page layouts.</p>;
  const types = [
    { value: "lead", label: "Leads" },
    { value: "deal", label: "Deals" },
    { value: "customer", label: "Customers" },
    ...(objects.data ?? []).map((o) => ({ value: `object-${o.key}`, label: o.plural })),
  ];
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-1" role="tablist" aria-label="Record type">
        {types.map((t) => (
          <button key={t.value} type="button" role="tab" aria-selected={type === t.value} onClick={() => setType(t.value)}
            className={cn("px-3 py-1.5 text-xs font-medium transition-colors", type === t.value ? "bg-primary text-primary-foreground" : "bg-surface-2 text-muted-foreground hover:bg-surface-3")}>
            {t.label}
          </button>
        ))}
      </div>
      <LayoutFor key={type} recordType={type} />
    </div>
  );
}

function LayoutFor({ recordType }: { recordType: string }) {
  const layout = useApi<PageLayout>(`/page-layouts/${recordType}`);
  // The saved layout, as sections to edit; edits are kept until the saved layout changes.
  const loaded = React.useMemo(
    () => layout.data?.sections.map((s) => ({ uid: uid(), title: s.title, fields: s.fields })) ?? null,
    [layout.data],
  );
  const [edit, setEdit] = React.useState<{ from: Section[] | null; sections: Section[] } | null>(null);
  const sections = edit && edit.from === loaded ? edit.sections : loaded;
  const setSections = (next: Section[] | null | ((current: Section[] | null) => Section[] | null)) =>
    setEdit((prev) => {
      const current = prev && prev.from === loaded ? prev.sections : loaded;
      const value = typeof next === "function" ? next(current) : next;
      return value ? { from: loaded, sections: value } : prev;
    });
  const [drag, setDrag] = React.useState<Drag>(null);
  const [over, setOver] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);

  if (layout.error) return <p role="alert" className="text-sm text-danger">{layout.error}</p>;
  if (!layout.data || !sections) return <p className="text-sm text-muted-foreground">Loading…</p>;
  const total = sections.reduce((n, s) => n + s.fields.length, 0);
  const core = !recordType.startsWith("object-");

  if (total === 0 && core) {
    return (
      <div className="border border-dashed border-border px-4 py-8 text-center text-sm text-muted-foreground">
        There are no custom fields on {recordType === "customer" ? "customers" : `${recordType}s`} yet, so there is nothing to arrange. <Link href="/custom-fields?workspace=crm-sales" className="text-accent hover:underline">Add a custom field</Link>.
      </div>
    );
  }

  function moveField(ref: string, toSection: string, beforeRef: string | null) {
    setSections((current) => {
      if (!current) return current;
      const field = current.flatMap((s) => s.fields).find((f) => f.ref === ref);
      if (!field || ref === beforeRef) return current;
      const without = current.map((s) => ({ ...s, fields: s.fields.filter((f) => f.ref !== ref) }));
      return without.map((s) => {
        if (s.uid !== toSection) return s;
        const at = beforeRef ? s.fields.findIndex((f) => f.ref === beforeRef) : -1;
        const fields = [...s.fields];
        fields.splice(at < 0 ? fields.length : at, 0, field);
        return { ...s, fields };
      });
    });
  }
  function moveSection(from: string, before: string) {
    setSections((current) => {
      if (!current || from === before) return current;
      const moving = current.find((s) => s.uid === from);
      if (!moving) return current;
      const rest = current.filter((s) => s.uid !== from);
      const at = rest.findIndex((s) => s.uid === before);
      rest.splice(at < 0 ? rest.length : at, 0, moving);
      return rest;
    });
  }
  function nudgeField(si: number, fi: number, by: number) {
    setSections((current) => {
      if (!current) return current;
      const next = current.map((s) => ({ ...s, fields: [...s.fields] }));
      const fields = next[si].fields;
      const target = fi + by;
      if (target >= 0 && target < fields.length) {
        [fields[fi], fields[target]] = [fields[target], fields[fi]];
      } else if (target < 0 && si > 0) {
        next[si - 1].fields.push(fields.splice(fi, 1)[0]);
      } else if (target >= fields.length && si < next.length - 1) {
        next[si + 1].fields.unshift(fields.splice(fi, 1)[0]);
      }
      return next;
    });
  }
  function nudgeSection(si: number, by: number) {
    setSections((current) => {
      if (!current) return current;
      const next = [...current];
      const target = si + by;
      if (target < 0 || target >= next.length) return current;
      [next[si], next[target]] = [next[target], next[si]];
      return next;
    });
  }
  function removeSection(si: number) {
    setSections((current) => {
      if (!current || current.length < 2) return current;
      const next = current.map((s) => ({ ...s, fields: [...s.fields] }));
      const [gone] = next.splice(si, 1);
      next[Math.max(0, si - 1)].fields.push(...gone.fields);
      return next;
    });
  }

  async function save() {
    if (!sections) return;
    if (sections.some((s) => !s.title.trim())) { toast.error("Give every section a name."); return; }
    setBusy(true);
    try {
      await api(`/page-layouts/${recordType}`, { method: "PUT", body: JSON.stringify({ sections: sections.map((s) => ({ title: s.title.trim(), fields: s.fields.map((f) => f.ref) })) }) });
      toast.success("Layout saved. Pages follow it now.");
      layout.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function reset() {
    if (!window.confirm("Go back to the default layout? Pages will look as they did before any change.")) return;
    setBusy(true);
    try {
      await api(`/page-layouts/${recordType}`, { method: "DELETE" });
      toast.success("Back to the default layout");
      layout.reload();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">
          {layout.data.isDefault ? <Badge variant="neutral">Default layout: the page as it is today</Badge> : <Badge variant="accent">Your layout</Badge>}
          <span className="ml-2">Drag a field by its handle to another place or section, or use the arrows.</span>
        </p>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" onClick={() => setSections([...sections, { uid: uid(), title: "New section", fields: [] }])} disabled={sections.length >= 20}><Plus className="size-3.5" />Section</Button>
          {!layout.data.isDefault && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void reset()}><RotateCcw className="size-3.5" />Reset</Button>}
          <Button size="sm" disabled={busy} onClick={() => void save()}>{busy ? "Saving…" : "Save layout"}</Button>
        </div>
      </div>
      {sections.map((section, si) => (
        <section key={section.uid}
          onDragOver={(e) => { if (drag) { e.preventDefault(); setOver(section.uid); } }}
          onDragLeave={() => setOver((o) => (o === section.uid ? null : o))}
          onDrop={(e) => {
            e.preventDefault();
            if (drag?.kind === "field") moveField(drag.ref, section.uid, null);
            if (drag?.kind === "section") moveSection(drag.uid, section.uid);
            setDrag(null); setOver(null);
          }}
          className={cn("border bg-surface", over === section.uid ? "border-accent" : "border-border")}>
          <div className="flex items-center gap-2 border-b border-border px-3 py-2">
            <span draggable onDragStart={() => setDrag({ kind: "section", uid: section.uid })} onDragEnd={() => { setDrag(null); setOver(null); }}
              className="cursor-grab text-muted-foreground" aria-hidden><GripVertical className="size-4" /></span>
            <Input aria-label="Section name" className="h-7 max-w-xs text-sm font-semibold" value={section.title} maxLength={60}
              onChange={(e) => setSections(sections.map((s) => (s.uid === section.uid ? { ...s, title: e.target.value } : s)))} />
            <span className="ml-auto flex items-center gap-1">
              <Button size="sm" variant="ghost" className="size-7 p-0" aria-label="Move section up" disabled={si === 0} onClick={() => nudgeSection(si, -1)}><ArrowUp className="size-3.5" /></Button>
              <Button size="sm" variant="ghost" className="size-7 p-0" aria-label="Move section down" disabled={si === sections.length - 1} onClick={() => nudgeSection(si, 1)}><ArrowDown className="size-3.5" /></Button>
              <Button size="sm" variant="ghost" className="size-7 p-0" aria-label="Remove section (its fields move up)" disabled={sections.length < 2} onClick={() => removeSection(si)}><Trash2 className="size-3.5 text-danger" /></Button>
            </span>
          </div>
          <ul className="flex min-h-12 flex-col gap-1 p-2">
            {section.fields.length === 0 && <li className="px-2 py-3 text-center text-xs text-muted-foreground">Drop fields here. An empty section is not shown on pages.</li>}
            {section.fields.map((field, fi) => (
              <li key={field.ref} draggable
                onDragStart={(e) => { e.stopPropagation(); setDrag({ kind: "field", ref: field.ref }); }}
                onDragEnd={() => { setDrag(null); setOver(null); }}
                onDragOver={(e) => { if (drag?.kind === "field") e.preventDefault(); }}
                onDrop={(e) => { if (drag?.kind === "field") { e.preventDefault(); e.stopPropagation(); moveField(drag.ref, section.uid, field.ref); setDrag(null); setOver(null); } }}
                className={cn("flex items-center gap-2 border border-border bg-surface-2 px-2 py-1.5 text-sm", drag?.kind === "field" && drag.ref === field.ref && "opacity-40")}>
                <GripVertical className="size-3.5 shrink-0 cursor-grab text-muted-foreground" aria-hidden />
                <span className="min-w-0 flex-1 truncate">{field.label}{field.required && <span className="text-danger"> *</span>}</span>
                <span className="hidden text-[11px] text-muted-foreground sm:inline">{TYPE_LABELS[field.type] ?? field.type}</span>
                <Button size="sm" variant="ghost" className="size-6 p-0" aria-label={`Move ${field.label} up`} disabled={si === 0 && fi === 0} onClick={() => nudgeField(si, fi, -1)}><ArrowUp className="size-3" /></Button>
                <Button size="sm" variant="ghost" className="size-6 p-0" aria-label={`Move ${field.label} down`} disabled={si === sections.length - 1 && fi === section.fields.length - 1} onClick={() => nudgeField(si, fi, 1)}><ArrowDown className="size-3" /></Button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
