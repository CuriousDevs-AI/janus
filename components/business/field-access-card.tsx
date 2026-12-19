"use client";
import * as React from "react";
import { toast } from "sonner";
import { EyeOff, Loader2, Lock, Pencil } from "lucide-react";
import { Button } from "@/components/ui/button";
import { SectionCard } from "@/components/settings/section-ui";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { roleLabel } from "@/lib/access";
import { cn } from "@/lib/utils";
import { FIELD_ACCESS_LABELS, type FieldAccessLevel } from "@/lib/crm/field-access";

type FieldInfo = { key: string; label: string; description: string; records: string[] };
type RoleAccess = { id: string; name: string; builtIn: boolean; fixed: boolean; fields: Record<string, FieldAccessLevel> };
type Loaded = { fields: FieldInfo[]; roles: RoleAccess[] };

const LEVELS: { value: FieldAccessLevel; icon: typeof Pencil }[] = [
  { value: "edit", icon: Pencil },
  { value: "read", icon: Lock },
  { value: "hidden", icon: EyeOff },
];

/**
 * Field access on CRM records, per role: for each sensitive field, whether people with the role
 * can edit it, only read it, or not see it at all. Every field starts at Edit, so nothing changes
 * until someone chooses. The server enforces it everywhere the record appears.
 */
export function FieldAccessCard({ canEdit }: { canEdit: boolean }) {
  const loaded = useApi<Loaded>(canEdit ? "/field-access" : null);
  const roles = React.useMemo(() => (loaded.data?.roles ?? []).filter((role) => !role.fixed), [loaded.data]);
  const [roleId, setRoleId] = React.useState<string>("");
  const role = roles.find((item) => item.id === roleId) ?? roles.find((item) => item.name === "agent") ?? roles[0];
  const [draft, setDraft] = React.useState<Record<string, FieldAccessLevel> | null>(null);
  const [saving, setSaving] = React.useState(false);
  const current = draft ?? role?.fields ?? {};
  const changed = role ? Object.entries(current).filter(([key, value]) => role.fields[key] !== value) : [];

  if (!canEdit) return null;

  async function save() {
    if (!role || !changed.length) return;
    setSaving(true);
    try {
      await api(`/field-access/${role.id}`, { method: "PUT", body: JSON.stringify({ fields: Object.fromEntries(changed) }) });
      toast.success(`Field access saved for ${roleLabel(role.name)}.`);
      setDraft(null);
      loaded.reload();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setSaving(false);
    }
  }

  const restricted = (item: RoleAccess) => Object.values(item.fields).filter((value) => value !== "edit").length;

  return (
    <SectionCard
      title="Field access on CRM records"
      description="Choose, for each role, which sensitive fields on leads, deals, customers and quotes its people can edit, only read, or not see at all. Janus applies it on the server: record pages, lists, exports, search, history and AI answers. The Owner always sees and edits everything."
    >
      {loaded.loading && !loaded.data ? <p className="text-sm text-muted-foreground">Loading field access…</p>
        : loaded.error ? <p className="text-sm text-danger">{loaded.error}</p>
        : !role ? <p className="text-sm text-muted-foreground">No roles to set.</p>
        : <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5 sm:max-w-sm">
            <label htmlFor="field-access-role" className="text-xs font-medium">Role</label>
            <select
              id="field-access-role"
              className="h-9 w-full border border-input bg-surface-2 px-2 text-sm"
              value={role.id}
              onChange={(event) => {
                if (changed.length && !window.confirm("Leave without saving the changes for this role?")) return;
                setDraft(null);
                setRoleId(event.target.value);
              }}
            >
              {roles.map((item) => {
                const count = restricted(item);
                return <option key={item.id} value={item.id}>{roleLabel(item.name)}{count ? ` · ${count} limited` : ""}</option>;
              })}
            </select>
          </div>
          <ul className="divide-y divide-border border border-border">
            {(loaded.data?.fields ?? []).map((field) => {
              const value = current[field.key] ?? "edit";
              return <li key={field.key} className="flex flex-col gap-2 px-3 py-2.5 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0">
                  <p className="text-sm font-medium">{field.label}</p>
                  <p className="text-xs text-muted-foreground">{field.description} <span className="text-muted-foreground/80">On {field.records.join(", ")}.</span></p>
                </div>
                <div role="radiogroup" aria-label={`${field.label} for ${roleLabel(role.name)}`} className="flex shrink-0 border border-border">
                  {LEVELS.map(({ value: level, icon: Icon }) => (
                    <button
                      key={level}
                      type="button"
                      role="radio"
                      aria-checked={value === level}
                      disabled={saving}
                      onClick={() => setDraft({ ...current, [field.key]: level })}
                      className={cn(
                        "inline-flex flex-1 items-center justify-center gap-1 px-2.5 py-1.5 text-xs transition-colors sm:flex-none",
                        value === level ? (level === "hidden" ? "bg-danger/10 font-medium text-danger" : level === "read" ? "bg-warning/10 font-medium text-warning" : "bg-accent/10 font-medium text-accent") : "text-muted-foreground hover:bg-surface-2 hover:text-foreground",
                      )}
                    >
                      <Icon className="size-3" />{FIELD_ACCESS_LABELS[level]}
                    </button>
                  ))}
                </div>
              </li>;
            })}
          </ul>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={!changed.length || saving} onClick={() => void save()}>{saving && <Loader2 className="size-3.5 animate-spin" />}Save for {roleLabel(role.name)}</Button>
            {changed.length > 0 && <Button size="sm" variant="ghost" disabled={saving} onClick={() => setDraft(null)}>Discard</Button>}
            <p className="text-xs text-muted-foreground">{changed.length ? `${changed.length} unsaved ${changed.length === 1 ? "change" : "changes"}.` : "Every change is recorded in Access history."}</p>
          </div>
        </div>}
    </SectionCard>
  );
}
