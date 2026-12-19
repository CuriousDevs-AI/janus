"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowDown, ArrowUp, Pencil, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { useSession } from "@/components/auth/session-provider";
import { can } from "@/lib/permissions";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { CoIcon } from "@/components/crm/custom-objects/co-icon";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  CO_FIELD_TYPES, CO_ICONS, LOOKUP_TARGETS, fieldKey,
  type CoAction, type CoField, type CoFieldType, type CoLookupTarget, type CustomObject, type RemovedObject,
} from "@/lib/crm/custom-objects";
import { formatDate } from "@/lib/format";

const selectClass = "h-8 w-full border border-input bg-surface px-2 text-sm text-foreground";
const ACTIONS: { value: CoAction; label: string }[] = [
  { value: "view", label: "See" },
  { value: "create", label: "Add" },
  { value: "edit", label: "Edit" },
  { value: "delete", label: "Delete" },
];

type RoleRow = { id: string; name: string; permissions: string[]; builtIn: boolean };
type FieldDraft = CoField & { saved: boolean; optionsText: string; uid: string };
type ObjectDraft = {
  key?: string;
  name: string;
  plural: string;
  icon: string;
  description: string;
  fields: FieldDraft[];
  primaryField: string;
  access: Record<string, CoAction[]>;
};

const ROLE_NAMES: Record<string, string> = { owner: "Owner", admin: "Admin", manager: "Manager", agent: "Sales rep", company_admin: "Company admin" };
const roleName = (name: string) => ROLE_NAMES[name] ?? name.replaceAll("_", " ");

/** What a role may do when the admin has not set it: the same rule as the server's access_of. */
function defaultAccess(role: RoleRow): CoAction[] {
  const perms = new Set(role.permissions);
  if (!perms.has("leads:read_own")) return [];
  if (perms.has("settings:manage")) return ["view", "create", "edit", "delete"];
  return perms.has("leads:write") ? ["view", "create", "edit"] : ["view"];
}

let uidSeed = 0;
const uid = () => `f${(uidSeed += 1)}`;

function toDraft(obj: CustomObject | null, roles: RoleRow[]): ObjectDraft {
  const access: Record<string, CoAction[]> = {};
  for (const role of roles) access[role.name] = obj?.roleAccess?.[role.name] ?? defaultAccess(role);
  if (!obj) {
    const first: FieldDraft = { key: "", label: "Name", type: "text", required: true, help: "", saved: false, optionsText: "", uid: uid() };
    return { name: "", plural: "", icon: "box", description: "", fields: [first], primaryField: first.uid, access };
  }
  const fields = obj.fields.map((f) => ({ ...f, help: f.help ?? "", saved: true, optionsText: (f.options ?? []).join(", "), uid: uid() }));
  return {
    key: obj.key,
    name: obj.name,
    plural: obj.plural,
    icon: obj.icon,
    description: obj.description,
    fields,
    primaryField: fields.find((f) => f.key === obj.primaryField)?.uid ?? fields[0]?.uid ?? "",
    access,
  };
}

/** CRM Management → Custom Objects: the company's own record types, their fields and who may use them. */
export function CustomObjectsSettings() {
  const session = useSession();
  const allowed = can(session, "settings:manage");
  const objects = useApi<CustomObject[]>(allowed ? "/custom-objects/manage" : null);
  const roles = useApi<RoleRow[]>(allowed ? "/roles" : null);
  const removed = useApi<RemovedObject[]>(allowed ? "/custom-objects/manage/removed" : null);
  const [draft, setDraft] = React.useState<ObjectDraft | null>(null);

  if (!allowed) return <p className="py-8 text-sm text-muted-foreground">Only people who manage the company&apos;s settings can set up custom objects.</p>;
  const rows = objects.data ?? [];
  const crmRoles = (roles.data ?? []).filter((r) => r.permissions.includes("leads:read_own"));

  async function remove(obj: CustomObject) {
    if (!window.confirm(`Remove ${obj.plural}? Its list leaves the menu for everyone and its ${obj.records ?? 0} records are no longer shown anywhere. The records are kept: you can restore it from Removed record types below.`)) return;
    try {
      await api(`/custom-objects/${obj.key}`, { method: "DELETE" });
      toast.success(`${obj.plural} removed`);
      objects.reload();
      removed.reload();
      window.dispatchEvent(new Event("janus:custom-objects-changed"));
    } catch (e) {
      toast.error(message(e));
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">
          {rows.length ? `${rows.length} record type${rows.length > 1 ? "s" : ""}` : "No custom record types yet."} Arrange their fields on the page in <Link href="/page-layouts?workspace=crm-sales" className="text-accent hover:underline">Page Layouts</Link>.
        </p>
        <Button size="sm" disabled={!roles.data} onClick={() => setDraft(toDraft(null, crmRoles))}><Plus className="size-3.5" />New record type</Button>
      </div>
      {objects.error && <p role="alert" className="text-sm text-danger">{objects.error}</p>}
      {rows.length === 0 && !objects.loading ? (
        <div className="border border-dashed border-border px-4 py-8 text-center text-sm text-muted-foreground">
          For example, a <strong>Site visit</strong> with a date, the visit fee in ₹, the engineer&apos;s notes and a link to the lead it was for.
        </div>
      ) : (
        <div className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Record type</TableHead>
                <TableHead>Fields</TableHead>
                <TableHead>Records</TableHead>
                <TableHead className="w-24">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((obj) => {
                return (
                  <TableRow key={obj.key}>
                    <TableCell>
                      <Link href={`/records/${obj.key}?workspace=crm-sales`} className="inline-flex items-center gap-2 font-medium hover:underline"><CoIcon name={obj.icon} className="size-4 text-accent" />{obj.plural}</Link>
                      {obj.description && <p className="mt-0.5 max-w-md truncate text-[11px] text-muted-foreground">{obj.description}</p>}
                    </TableCell>
                    <TableCell className="text-xs">{obj.fields.length}</TableCell>
                    <TableCell className="text-xs">{obj.records ?? 0}</TableCell>
                    <TableCell>
                      <div className="flex gap-1">
                        <Button variant="ghost" size="sm" className="size-7 p-0" aria-label={`Edit ${obj.plural}`} disabled={!roles.data} onClick={() => setDraft(toDraft(obj, crmRoles))}><Pencil className="size-3.5" /></Button>
                        <Button variant="ghost" size="sm" className="size-7 p-0" aria-label={`Remove ${obj.plural}`} onClick={() => void remove(obj)}><Trash2 className="size-3.5 text-danger" /></Button>
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      <RemovedTypes
        rows={removed.data ?? []}
        error={removed.error}
        onChanged={() => { objects.reload(); removed.reload(); window.dispatchEvent(new Event("janus:custom-objects-changed")); }}
      />
      {draft && (
        <ObjectDialog
          draft={draft}
          setDraft={setDraft}
          roles={crmRoles}
          others={rows.filter((o) => o.key !== draft.key)}
          onSaved={() => { objects.reload(); window.dispatchEvent(new Event("janus:custom-objects-changed")); }}
        />
      )}
    </div>
  );
}

/** Record types an admin removed: hidden from everyone with their records kept. Restore brings
 * one back as it was; Delete for good removes it and its records once nothing links to it. */
function RemovedTypes({ rows, error, onChanged }: { rows: RemovedObject[]; error?: string | null; onChanged: () => void }) {
  const [busy, setBusy] = React.useState<string | null>(null);
  const [purging, setPurging] = React.useState<RemovedObject | null>(null);
  const [typed, setTyped] = React.useState("");
  if (!rows.length && !error) return null;

  async function restore(obj: RemovedObject) {
    setBusy(obj.key);
    try {
      await api(`/custom-objects/${obj.key}/restore`, { method: "POST" });
      toast.success(`${obj.plural} restored with ${obj.records} record${obj.records === 1 ? "" : "s"}`);
      onChanged();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(null);
    }
  }

  async function purge() {
    if (!purging) return;
    setBusy(purging.key);
    try {
      await api(`/custom-objects/${purging.key}/purge`, { method: "POST", body: JSON.stringify({ confirm: typed }) });
      toast.success(`${purging.plural} and its records deleted for good`);
      setPurging(null);
      onChanged();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(null);
    }
  }

  const matches = purging != null && typed.trim().replace(/\s+/g, " ").toLowerCase() === purging.plural.toLowerCase();
  return (
    <section className="mt-6 flex flex-col gap-2 border-t border-border pt-4">
      <h3 className="text-sm font-semibold">Removed record types</h3>
      <p className="text-xs text-muted-foreground">Hidden from everyone, with their records kept. Restore one to bring back its list and records as they were, or delete it for good.</p>
      {error && <p role="alert" className="text-sm text-danger">{error}</p>}
      <div className="overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Record type</TableHead>
              <TableHead>Records</TableHead>
              <TableHead className="hidden sm:table-cell">Removed</TableHead>
              <TableHead className="w-48">Actions</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((obj) => (
              <TableRow key={obj.key}>
                <TableCell>
                  <span className="inline-flex items-center gap-2 font-medium text-muted-foreground"><CoIcon name={obj.icon} className="size-4" />{obj.plural}</span>
                  {obj.linkedBy.length > 0 && <p className="mt-0.5 text-[11px] text-muted-foreground">Linked from {obj.linkedBy.join(", ")}</p>}
                </TableCell>
                <TableCell className="text-xs">{obj.records}</TableCell>
                <TableCell className="hidden text-xs text-muted-foreground sm:table-cell">{formatDate(obj.removedAt)}</TableCell>
                <TableCell>
                  <div className="flex flex-wrap gap-1">
                    <Button size="sm" variant="secondary" disabled={busy === obj.key} onClick={() => void restore(obj)}>Restore</Button>
                    <Button size="sm" variant="ghost" className="text-danger" disabled={busy === obj.key || obj.linkedBy.length > 0}
                      title={obj.linkedBy.length ? `Remove the link field in ${obj.linkedBy.join(", ")} first` : undefined}
                      onClick={() => { setTyped(""); setPurging(obj); }}>Delete for good</Button>
                  </div>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {purging && (
        <Dialog open onOpenChange={(open) => { if (!open) setPurging(null); }}>
          <DialogContent className="sm:max-w-md">
            <DialogHeader>
              <DialogTitle>Delete {purging.plural} for good?</DialogTitle>
              <DialogDescription>
                This deletes the record type and all {purging.records} of its record{purging.records === 1 ? "" : "s"}, with their links to leads, deals and customers. It cannot be undone.
              </DialogDescription>
            </DialogHeader>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="co-purge">Type <strong>{purging.plural}</strong> to confirm</Label>
              <Input id="co-purge" autoComplete="off" value={typed} onChange={(e) => setTyped(e.target.value)} />
            </div>
            <DialogFooter>
              <Button variant="secondary" onClick={() => setPurging(null)}>Cancel</Button>
              <Button variant="destructive" disabled={!matches || busy === purging.key} onClick={() => void purge()}>
                {busy === purging.key ? "Deleting…" : "Delete for good"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </section>
  );
}

function ObjectDialog({ draft, setDraft, roles, others, onSaved }: {
  draft: ObjectDraft;
  setDraft: (d: ObjectDraft | null) => void;
  roles: RoleRow[];
  others: CustomObject[];
  onSaved: () => void;
}) {
  const [busy, setBusy] = React.useState(false);
  const update = (patch: Partial<ObjectDraft>) => setDraft({ ...draft, ...patch });
  const setField = (i: number, patch: Partial<FieldDraft>) => update({ fields: draft.fields.map((f, j) => (j === i ? { ...f, ...patch } : f)) });
  const move = (i: number, by: number) => {
    const fields = [...draft.fields];
    const [f] = fields.splice(i, 1);
    fields.splice(i + by, 0, f);
    update({ fields });
  };
  const lookupObjects = [...others, ...(draft.key ? [{ key: draft.key, plural: draft.plural || "This type" }] : [])];

  async function save() {
    if (!draft.name.trim() || !draft.plural.trim()) { toast.error("Give the record type a name and a plural."); return; }
    const taken: string[] = draft.fields.filter((f) => f.saved).map((f) => f.key);
    const fields = draft.fields.map((f) => {
      const key = f.saved ? f.key : fieldKey(f.label, taken);
      if (!f.saved) taken.push(key);
      const out: CoField = { key, label: f.label.trim(), type: f.type, required: f.required, help: f.help?.trim() ?? "" };
      if (f.type === "select" || f.type === "multiselect") out.options = f.optionsText.split(",").map((o) => o.trim()).filter(Boolean);
      if (f.type === "lookup") out.lookup = f.lookup?.target === "object" ? { target: "object", objectKey: f.lookup.objectKey ?? null } : { target: f.lookup?.target ?? "lead" };
      return { uid: f.uid, field: out };
    });
    const primary = fields.find((f) => f.uid === draft.primaryField)?.field.key ?? "";
    const roleAccess: Record<string, CoAction[]> = {};
    for (const role of roles) {
      const chosen = draft.access[role.name] ?? [];
      const plain = defaultAccess(role);
      if (chosen.length !== plain.length || chosen.some((a) => !plain.includes(a))) roleAccess[role.name] = chosen;
    }
    const body = {
      name: draft.name.trim(),
      plural: draft.plural.trim(),
      icon: draft.icon,
      description: draft.description.trim(),
      fields: fields.map((f) => f.field),
      primaryField: primary,
      roleAccess,
    };
    setBusy(true);
    try {
      if (draft.key) await api(`/custom-objects/${draft.key}`, { method: "PUT", body: JSON.stringify(body) });
      else await api("/custom-objects", { method: "POST", body: JSON.stringify(body) });
      toast.success(draft.key ? `${body.plural} saved` : `${body.plural} added to the CRM menu`);
      setDraft(null);
      onSaved();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) setDraft(null); }}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>{draft.key ? `Edit ${draft.plural}` : "New record type"}</DialogTitle>
          <DialogDescription>A field&apos;s type is fixed once saved, so the values already kept stay right. To change it, add a new field.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5"><Label htmlFor="co-name">Name (one)</Label><Input id="co-name" placeholder="Site visit" value={draft.name} onChange={(e) => update({ name: e.target.value })} /></div>
          <div className="flex flex-col gap-1.5"><Label htmlFor="co-plural">Name (many)</Label><Input id="co-plural" placeholder="Site visits" value={draft.plural} onChange={(e) => update({ plural: e.target.value })} /></div>
          <div className="flex flex-col gap-1.5 sm:col-span-2"><Label htmlFor="co-desc">What it is for (optional)</Label><Input id="co-desc" placeholder="Visits our engineers make before an installation" value={draft.description} onChange={(e) => update({ description: e.target.value })} /></div>
          <div className="flex flex-col gap-1.5 sm:col-span-2">
            <Label>Icon</Label>
            <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Icon">
              {Object.entries(CO_ICONS).map(([name, Icon]) => (
                <button key={name} type="button" role="radio" aria-checked={draft.icon === name} aria-label={name}
                  onClick={() => update({ icon: name })}
                  className={`flex size-8 items-center justify-center border ${draft.icon === name ? "border-accent bg-accent-muted text-accent" : "border-border text-muted-foreground hover:bg-surface-2"}`}>
                  <Icon className="size-4" />
                </button>
              ))}
            </div>
          </div>
        </div>

        <section className="mt-2 flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold">Fields</h3>
            <Button size="sm" variant="secondary" disabled={draft.fields.length >= 60}
              onClick={() => update({ fields: [...draft.fields, { key: "", label: "", type: "text", required: false, help: "", saved: false, optionsText: "", uid: uid() }] })}>
              <Plus className="size-3.5" />Add field
            </Button>
          </div>
          {draft.fields.map((f, i) => (
            <div key={f.uid} className="grid gap-2 border border-border p-3 sm:grid-cols-[1fr_160px_auto]">
              <div className="flex flex-col gap-1">
                <Label htmlFor={`co-f-${f.uid}`} className="text-[11px]">Field name</Label>
                <Input id={`co-f-${f.uid}`} className="h-8" value={f.label} onChange={(e) => setField(i, { label: e.target.value })} />
              </div>
              <div className="flex flex-col gap-1">
                <Label htmlFor={`co-t-${f.uid}`} className="text-[11px]">Type</Label>
                <select id={`co-t-${f.uid}`} className={selectClass} value={f.type} disabled={f.saved}
                  onChange={(e) => setField(i, { type: e.target.value as CoFieldType, lookup: e.target.value === "lookup" ? { target: "lead" } : undefined })}>
                  {CO_FIELD_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                </select>
              </div>
              <div className="flex items-end gap-1">
                <label className="flex h-8 items-center gap-1.5 text-xs"><input type="checkbox" checked={f.required || draft.primaryField === f.uid} disabled={draft.primaryField === f.uid} onChange={(e) => setField(i, { required: e.target.checked })} />Required</label>
                <Button size="sm" variant="ghost" className="size-7 p-0" aria-label="Move up" disabled={i === 0} onClick={() => move(i, -1)}><ArrowUp className="size-3.5" /></Button>
                <Button size="sm" variant="ghost" className="size-7 p-0" aria-label="Move down" disabled={i === draft.fields.length - 1} onClick={() => move(i, 1)}><ArrowDown className="size-3.5" /></Button>
                <Button size="sm" variant="ghost" className="size-7 p-0" aria-label="Remove field" disabled={draft.fields.length === 1 || draft.primaryField === f.uid}
                  onClick={() => update({ fields: draft.fields.filter((_, j) => j !== i) })}><Trash2 className="size-3.5 text-danger" /></Button>
              </div>
              {(f.type === "select" || f.type === "multiselect") && (
                <div className="flex flex-col gap-1 sm:col-span-3">
                  <Label className="text-[11px]">Choices, separated by commas</Label>
                  <Input className="h-8" placeholder="Survey, Installation, Repair" value={f.optionsText} onChange={(e) => setField(i, { optionsText: e.target.value })} />
                </div>
              )}
              {f.type === "lookup" && (
                <div className="grid gap-2 sm:col-span-3 sm:grid-cols-2">
                  <div className="flex flex-col gap-1">
                    <Label className="text-[11px]">Links to</Label>
                    <select className={selectClass} value={f.lookup?.target ?? "lead"} disabled={f.saved}
                      onChange={(e) => setField(i, { lookup: { target: e.target.value as CoLookupTarget, objectKey: e.target.value === "object" ? lookupObjects[0]?.key ?? null : null } })}>
                      {LOOKUP_TARGETS.filter((t) => t.value !== "object" || lookupObjects.length > 0).map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                    </select>
                  </div>
                  {f.lookup?.target === "object" && (
                    <div className="flex flex-col gap-1">
                      <Label className="text-[11px]">Which record type</Label>
                      <select className={selectClass} value={f.lookup.objectKey ?? ""} disabled={f.saved}
                        onChange={(e) => setField(i, { lookup: { target: "object", objectKey: e.target.value } })}>
                        {lookupObjects.map((o) => <option key={o.key} value={o.key}>{o.plural}</option>)}
                      </select>
                    </div>
                  )}
                </div>
              )}
              <div className="flex flex-col gap-1 sm:col-span-3">
                <Input className="h-7 text-xs" placeholder="Help text shown under the field (optional)" value={f.help ?? ""} onChange={(e) => setField(i, { help: e.target.value })} aria-label="Help text" />
              </div>
            </div>
          ))}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="co-primary">Field that names each record</Label>
            <select id="co-primary" className={selectClass} value={draft.primaryField} onChange={(e) => update({ primaryField: e.target.value })}>
              {draft.fields.filter((f) => !["lookup", "multiselect", "checkbox", "longtext"].includes(f.type)).map((f) => <option key={f.uid} value={f.uid}>{f.label || "(unnamed field)"}</option>)}
            </select>
            <p className="text-[11px] text-muted-foreground">Shown in lists, links and search. It is always required.</p>
          </div>
        </section>

        <section className="mt-2 flex flex-col gap-2">
          <h3 className="text-sm font-semibold">Who may do what</h3>
          <p className="text-[11px] text-muted-foreground">Roles that manage settings may always do everything. Roles that cannot open the CRM never see custom records.</p>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-[11px] text-muted-foreground">
                  <th className="py-1.5 pr-3 font-medium">Role</th>
                  {ACTIONS.map((a) => <th key={a.value} className="px-2 py-1.5 text-center font-medium">{a.label}</th>)}
                </tr>
              </thead>
              <tbody>
                {roles.map((role) => {
                  const locked = role.permissions.includes("settings:manage");
                  const chosen = draft.access[role.name] ?? [];
                  return (
                    <tr key={role.id} className="border-b border-border">
                      <td className="py-1.5 pr-3 capitalize">{roleName(role.name)}{!role.builtIn && <Badge variant="neutral" className="ml-1.5 text-[10px] normal-case">custom</Badge>}</td>
                      {ACTIONS.map((a) => (
                        <td key={a.value} className="px-2 py-1.5 text-center">
                          <input type="checkbox" aria-label={`${roleName(role.name)} may ${a.label.toLowerCase()}`} disabled={locked} checked={locked || chosen.includes(a.value)}
                            onChange={(e) => {
                              let next = e.target.checked ? [...chosen, a.value] : chosen.filter((x) => x !== a.value);
                              if (a.value === "view" && !e.target.checked) next = [];
                              if (a.value !== "view" && e.target.checked && !next.includes("view")) next = ["view", ...next];
                              update({ access: { ...draft.access, [role.name]: ACTIONS.map((x) => x.value).filter((x) => next.includes(x)) } });
                            }} />
                        </td>
                      ))}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <DialogFooter>
          <Button variant="secondary" onClick={() => setDraft(null)}>Cancel</Button>
          <Button onClick={() => void save()} disabled={busy}>{busy ? "Saving…" : "Save"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
