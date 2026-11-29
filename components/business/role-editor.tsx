"use client";

import * as React from "react";
import { toast } from "sonner";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useSession } from "@/components/auth/session-provider";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { roleLabel } from "@/lib/access";
import { groupsFor, permissionLabel, PERMISSION_GROUPS } from "@/components/business/role-permissions";

type Role = { id: string; name: string; permissions: string[]; builtIn?: boolean; members?: number };

/** A role's powers in a sentence: the workspaces and controls it gives, in the matrix's words. */
export function rolePowers(permissions: string[]) {
  const held = new Set(permissions);
  const groups = PERMISSION_GROUPS.map((group) => ({ title: group.title, count: group.items.filter(([key]) => held.has(key)).length })).filter((group) => group.count);
  return groups.length ? groups.map((group) => `${group.title} (${group.count})`).join(", ") : "only their own HR record";
}

/**
 * Makes or changes one of the company's own roles: a name and the permissions it holds, chosen from
 * the server's list and grouped by workspace. Started from a built-in role it copies that role's
 * permissions. Permissions the editor does not hold are shown but cannot be ticked, as the server
 * refuses them.
 */
export function RoleEditor({ role, from, onClose, onSaved }: { role?: Role; from?: Role; onClose: () => void; onSaved: () => void }) {
  const session = useSession();
  const allowed = useApi<{ permissions: string[] }>("/roles/permissions");
  const owner = (session.tenant.role ?? "").toLowerCase() === "owner" || session.permissions.includes("*");
  const mine = new Set(session.permissions);
  const start = role ?? from;
  const [name, setName] = React.useState(role?.name ?? (from ? `${roleLabel(from.name)} (copy)` : ""));
  const [chosen, setChosen] = React.useState<Set<string>>(() => new Set((start?.permissions ?? []).filter((key) => key !== "hr:self")));
  const [saving, setSaving] = React.useState(false);
  const groups = groupsFor(allowed.data?.permissions ?? []);
  const mayGive = (key: string) => owner || mine.has(key);
  const toggle = (key: string) => setChosen((current) => { const next = new Set(current); if (next.has(key)) next.delete(key); else next.add(key); return next; });
  const valid = name.trim().length >= 2;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!valid) return;
    setSaving(true);
    // Only what the server allows: a copied built-in role may hold the Owner's own sharing.
    const known = new Set(allowed.data?.permissions ?? []);
    const body = JSON.stringify({ name: name.trim(), permissions: [...chosen].filter((key) => known.has(key)).sort() });
    try {
      await api(role ? `/roles/${role.id}` : "/roles", { method: role ? "PATCH" : "POST", body });
      toast.success(role ? `${name.trim()} saved.` : `${name.trim()} created. Give it to people in Members.`);
      onSaved();
    } catch (error) { toast.error(message(error)); setSaving(false); }
  }

  return <Dialog open onOpenChange={(open) => { if (!open && !saving) onClose(); }}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
      <form onSubmit={save} className="flex flex-col gap-4">
        <DialogHeader>
          <DialogTitle>{role ? `Edit ${role.name}` : from ? `New role from ${roleLabel(from.name)}` : "New role"}</DialogTitle>
          <DialogDescription>Tick what people in this role may do. Everyone also keeps their own HR record (profile, leave, payslips).{role && (role.members ?? 0) > 0 ? ` ${role.members} ${role.members === 1 ? "person holds" : "people hold"} it; changes apply to them at once.` : ""}</DialogDescription>
        </DialogHeader>
        <div className="grid gap-1.5"><Label htmlFor="role-name">Name</Label><Input id="role-name" value={name} onChange={(event) => setName(event.target.value)} maxLength={60} placeholder="e.g. Accounts desk" autoFocus /></div>
        {allowed.loading ? <p className="text-sm text-muted-foreground">Loading permissions…</p> : allowed.error ? <p className="text-sm text-danger">{allowed.error}</p>
          : <div className="grid gap-3 sm:grid-cols-2">{groups.map((group) => {
            const ticked = group.items.filter(([key]) => chosen.has(key)).length;
            return <fieldset key={group.title} className="border border-border p-3">
              <legend className="px-1 text-xs font-semibold">{group.title} <span className="font-normal text-muted-foreground">{ticked}/{group.items.length}</span></legend>
              <div className="grid gap-1">{group.items.map(([key]) => {
                const blocked = !mayGive(key) && !chosen.has(key);
                return <label key={key} className={`flex items-start gap-2 py-0.5 text-sm ${blocked ? "opacity-50" : ""}`} title={blocked ? "You do not hold this yourself, so you cannot give it" : key}>
                  <input type="checkbox" className="mt-1" checked={chosen.has(key)} disabled={blocked} onChange={() => toggle(key)} />
                  <span>{permissionLabel(key)}</span>
                </label>;
              })}</div>
            </fieldset>;
          })}</div>}
        {!owner && <p className="text-xs text-muted-foreground">You can only give what you hold yourself. Ask an Owner for a role that does more.</p>}
        <DialogFooter><Button type="button" variant="secondary" disabled={saving} onClick={onClose}>Cancel</Button><Button type="submit" disabled={!valid || saving || allowed.loading}>{saving && <Loader2 className="size-3.5 animate-spin" />}{role ? "Save role" : "Create role"}</Button></DialogFooter>
      </form>
    </DialogContent>
  </Dialog>;
}
