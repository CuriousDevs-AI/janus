"use client";
import { useState } from "react";
import { toast } from "sonner";
import { Plus, Trash2 } from "lucide-react";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { CrmWorkspace } from "@/lib/api/types";
import type { FieldMap, FilterRule, OwnerRule, PluginRoute, RepeatMode } from "@/lib/api/plugins-types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type Member = { user_id: string; name: string; email: string; status: string };

const selectClass = "h-8 w-full border border-border bg-surface px-2 text-xs text-foreground focus:border-accent focus:outline-none";
const TARGETS = [
  ["name", "Name"], ["phone", "Phone"], ["email", "Email"], ["company", "Company"], ["requirement", "Requirement"],
  ["campaign", "Campaign"], ["recording_url", "Call recording URL"], ["recording_reference", "Recording reference"], ["owner_email", "Owner's email"],
] as const;
const OWNER_RULES: [OwnerRule, string, string][] = [
  ["crm_rule", "As the CRM assigns", "The CRM's round-robin when it is on; otherwise the person below."],
  ["fixed", "Always one person", "Every lead from this source goes to them (a known customer keeps their rep)."],
  ["round_robin", "Take turns", "The people you pick get leads in turn; people who left are skipped."],
  ["by_field", "By a field", "For example by city or product: the person set for the value, else the CRM's rule."],
];

/** How one source lands in one CRM: the settings sheet of a Lead Sources row. */
export function RouteSettings({ route, crms, onSaved }: { route: PluginRoute; crms: CrmWorkspace[]; onSaved: () => void }) {
  const members = useApi<Member[]>("/members");
  const people = (members.data ?? []).filter((m) => m.status === "active");
  const [crmId, setCrmId] = useState(route.crmId ?? crms.find((c) => c.isDefault)?.id ?? "");
  const [stage, setStage] = useState(route.stage ?? "new");
  const [rule, setRule] = useState<OwnerRule>(route.ownerRule);
  const [person, setPerson] = useState(route.ownerRules.userId ? String(route.ownerRules.userId) : "");
  const [turns, setTurns] = useState<string[]>((route.ownerRules.members ?? []).map(String));
  const [field, setField] = useState(route.ownerRules.field ?? "city");
  const [byValue, setByValue] = useState<{ value: string; userId: string }[]>((route.ownerRules.rules ?? []).map((r) => ({ value: r.value, userId: String(r.userId) })));
  const [label, setLabel] = useState(route.sourceLabel);
  const [repeat, setRepeat] = useState<RepeatMode>(route.repeatMode);
  const [filters, setFilters] = useState<{ field: string; values: string }[]>(route.filter.map((f) => ({ field: f.field, values: f.values.join(", ") })));
  const [custom, setCustom] = useState(route.fieldMapping !== null);
  const [mapping, setMapping] = useState<FieldMap[]>(route.fieldMapping ?? route.endpointMapping);
  const [busy, setBusy] = useState(false);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    const body: Record<string, unknown> = { crmId: crmId ? Number(crmId) : null, sourceLabel: label };
    if (!route.singleRoute) {
      const ownerRules: Record<string, unknown> = { userId: person ? Number(person) : null };
      if (rule === "round_robin") ownerRules.members = turns.map(Number);
      if (rule === "by_field") {
        ownerRules.field = field.trim();
        ownerRules.rules = byValue.filter((r) => r.value.trim() && r.userId).map((r) => ({ value: r.value.trim(), userId: Number(r.userId) }));
      }
      const cleanFilters: FilterRule[] = filters
        .map((f) => ({ field: f.field.trim(), values: f.values.split(",").map((v) => v.trim()).filter(Boolean) }))
        .filter((f) => f.field && f.values.length);
      Object.assign(body, {
        stage,
        ownerRule: rule,
        ownerRules,
        repeatMode: repeat,
        filter: cleanFilters,
        ...(custom ? { fieldMapping: mapping.filter((m) => m.rawField.trim()) } : { clear: ["fieldMapping"] }),
      });
    }
    try {
      await api(`/plugins/routes/${route.id}`, { method: "PATCH", body: JSON.stringify(body) });
      toast.success("Saved. New leads use these settings; ones already received keep theirs.");
      onSaved();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  const personSelect = (value: string, onChange: (v: string) => void, id: string, empty = "Nobody (unassigned)") => (
    <select id={id} className={selectClass} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">{empty}</option>
      {people.map((p) => <option key={p.user_id} value={p.user_id}>{p.name || p.email}</option>)}
    </select>
  );

  return (
    <form onSubmit={(e) => void save(e)} className="flex flex-col gap-5">
      <div className="grid gap-1.5">
        <Label htmlFor="route-crm">CRM pipeline</Label>
        <select id="route-crm" className={selectClass} value={crmId} onChange={(e) => setCrmId(e.target.value)}>
          {crms.map((c) => <option key={c.id} value={c.id}>{c.name}{c.isDefault ? " (default)" : ""}</option>)}
        </select>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor="route-label">Source label on each lead</Label>
        <Input id="route-label" value={label} maxLength={120} placeholder={`${route.pluginName} – ${route.connectionLabel}`} onChange={(e) => setLabel(e.target.value)} />
      </div>

      {route.singleRoute ? (
        <p className="border border-border bg-surface-2 p-3 text-xs text-muted-foreground">
          Every chat on this {route.plugin === "email_inbox" ? "inbox" : "number"} is filed in one CRM. Who answers new chats, keywords and reply targets are set in Chats → Routing.
        </p>
      ) : (
        <>
          <div className="grid gap-1.5">
            <Label htmlFor="route-stage">Starting stage</Label>
            <select id="route-stage" className={selectClass} value={stage} onChange={(e) => setStage(e.target.value)}>
              <option value="new">New</option>
              <option value="contacted">Contacted</option>
              <option value="qualified">Qualified</option>
            </select>
          </div>

          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1 text-xs font-medium">Who gets the leads</legend>
            {OWNER_RULES.map(([key, text, help]) => (
              <label key={key} className="flex items-start gap-2 text-xs">
                <input type="radio" name="owner-rule" checked={rule === key} onChange={() => setRule(key)} className="mt-0.5" />
                <span><span className="font-medium">{text}</span><span className="block text-muted-foreground">{help}</span></span>
              </label>
            ))}
            {rule === "round_robin" && (
              <div className="flex flex-col gap-1 border border-border p-2">
                {people.map((p) => (
                  <label key={p.user_id} className="flex items-center gap-2 text-xs">
                    <input type="checkbox" checked={turns.includes(p.user_id)} onChange={(e) => setTurns(e.target.checked ? [...turns, p.user_id] : turns.filter((t) => t !== p.user_id))} />
                    {p.name || p.email}
                  </label>
                ))}
              </div>
            )}
            {rule === "by_field" && (
              <div className="flex flex-col gap-2 border border-border p-2">
                <div className="grid gap-1">
                  <Label htmlFor="route-field">Field</Label>
                  <Input id="route-field" value={field} maxLength={200} placeholder="city" onChange={(e) => setField(e.target.value)} />
                </div>
                {byValue.map((row, index) => (
                  <div key={index} className="flex items-center gap-2">
                    <Input aria-label="Value" value={row.value} placeholder="Pune" onChange={(e) => setByValue(byValue.map((r, i) => i === index ? { ...r, value: e.target.value } : r))} />
                    {personSelect(row.userId, (v) => setByValue(byValue.map((r, i) => i === index ? { ...r, userId: v } : r)), `by-${index}`, "Choose a person")}
                    <Button type="button" size="sm" variant="ghost" aria-label="Remove" onClick={() => setByValue(byValue.filter((_, i) => i !== index))}><Trash2 /></Button>
                  </div>
                ))}
                <Button type="button" size="sm" variant="ghost" className="self-start" onClick={() => setByValue([...byValue, { value: "", userId: "" }])}><Plus /> Add a value</Button>
              </div>
            )}
            <div className="grid gap-1">
              <Label htmlFor="route-person">{rule === "fixed" ? "The person" : "Otherwise"}</Label>
              {personSelect(person, setPerson, "route-person")}
            </div>
          </fieldset>

          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1 text-xs font-medium">When a known customer enquires again</legend>
            <label className="flex items-start gap-2 text-xs">
              <input type="radio" name="repeat" checked={repeat === "open_lead"} onChange={() => setRepeat("open_lead")} className="mt-0.5" />
              <span><span className="font-medium">Add it to their open lead</span><span className="block text-muted-foreground">A note on the lead they already have in this CRM, which moves to the top. Best for IndiaMART and ads, where buyers ask again and again.</span></span>
            </label>
            <label className="flex items-start gap-2 text-xs">
              <input type="radio" name="repeat" checked={repeat === "new_lead"} onChange={() => setRepeat("new_lead")} className="mt-0.5" />
              <span><span className="font-medium">Always make a new lead</span></span>
            </label>
          </fieldset>

          <div className="flex flex-col gap-2">
            <p className="text-xs font-medium">Only take leads where (optional)</p>
            {filters.map((row, index) => (
              <div key={index} className="flex items-center gap-2">
                <Input aria-label="Field" value={row.field} placeholder="campaign" onChange={(e) => setFilters(filters.map((f, i) => i === index ? { ...f, field: e.target.value } : f))} />
                <Input aria-label="Values" value={row.values} placeholder="Diwali, Expo" onChange={(e) => setFilters(filters.map((f, i) => i === index ? { ...f, values: e.target.value } : f))} />
                <Button type="button" size="sm" variant="ghost" aria-label="Remove" onClick={() => setFilters(filters.filter((_, i) => i !== index))}><Trash2 /></Button>
              </div>
            ))}
            <Button type="button" size="sm" variant="ghost" className="self-start" onClick={() => setFilters([...filters, { field: "", values: "" }])}><Plus /> Add a condition</Button>
            <p className="text-[11px] text-muted-foreground">Values are separated by commas; any one matches. Leave empty to take every lead.</p>
          </div>

          {route.plugin !== "csv_import" && (
            <div className="flex flex-col gap-2">
              <label className="flex items-center gap-2 text-xs font-medium">
                <input type="checkbox" checked={custom} onChange={(e) => setCustom(e.target.checked)} />
                Map the provider&apos;s fields myself
              </label>
              {custom ? (
                <>
                  {mapping.map((row, index) => (
                    <div key={index} className="flex items-center gap-2">
                      <Input aria-label="Provider field" value={row.rawField} placeholder="caller.number" onChange={(e) => setMapping(mapping.map((m, i) => i === index ? { ...m, rawField: e.target.value } : m))} />
                      <select aria-label="Janus field" className={selectClass} value={row.mapsTo} onChange={(e) => setMapping(mapping.map((m, i) => i === index ? { ...m, mapsTo: e.target.value } : m))}>
                        {TARGETS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
                      </select>
                      <Button type="button" size="sm" variant="ghost" aria-label="Remove" onClick={() => setMapping(mapping.filter((_, i) => i !== index))}><Trash2 /></Button>
                    </div>
                  ))}
                  {mapping.length < 8 && <Button type="button" size="sm" variant="ghost" className="self-start" onClick={() => setMapping([...mapping, { rawField: "", mapsTo: "requirement" }])}><Plus /> Add a field</Button>}
                </>
              ) : (
                <p className="text-[11px] text-muted-foreground">Using {route.pluginName}&apos;s standard fields: {route.endpointMapping.map((m) => `${m.rawField} → ${m.mapsTo}`).join(", ") || "as sent"}.</p>
              )}
            </div>
          )}
        </>
      )}
      <Button disabled={busy} className="self-start">{busy ? "Saving…" : "Save"}</Button>
    </form>
  );
}
