"use client";
import { useState } from "react";
import { Plus, X } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { ChatAgent, CrmWorkspace } from "@/lib/api/types";
import { selectClass } from "@/components/lead-sources/connection-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

interface Routing {
  slaFirstMinutes: number | null;
  slaNextMinutes: number | null;
  reassignMinutes: number | null;
  crmId: string | null;
  crmName: string | null;
  closedLeadRule: "new" | "reopen";
  fallbackUserId: string | null;
  rules: { keyword: string; userId: string }[];
}

/**
 * Where this number's chats go: the CRM workspace for new leads, what a returning customer gets,
 * keyword rules, and who hears about chats nobody can take. The rest of the order (the lead's
 * owner, then the workspace's round-robin) is set on the workspace itself.
 */
export function ChatRouting({ numberId }: { numberId?: string }) {
  const query = numberId ? `?number_id=${numberId}` : "";
  const routing = useApi<Routing>(`/whatsapp/routing${query}`);
  const workspaces = useApi<CrmWorkspace[]>("/crm-workspaces");
  const agents = useApi<ChatAgent[]>("/whatsapp/agents");
  // Edits sit over what was loaded until saved.
  const [edited, setForm] = useState<Routing | null>(null);
  const [busy, setBusy] = useState(false);
  const form = edited ?? routing.data ?? null;
  if (!form) return routing.error ? <p className="text-sm text-danger">{routing.error}</p> : null;

  const set = (patch: Partial<Routing>) => setForm({ ...form, ...patch });
  async function save() {
    if (!form) return;
    setBusy(true);
    try {
      const saved = await api<Routing>(`/whatsapp/routing${query}`, {
        method: "PUT",
        body: JSON.stringify({
          slaFirstMinutes: form.slaFirstMinutes || null,
          slaNextMinutes: form.slaNextMinutes || null,
          reassignMinutes: form.reassignMinutes || null,
          crmId: form.crmId ? Number(form.crmId) : null,
          closedLeadRule: form.closedLeadRule,
          fallbackUserId: form.fallbackUserId ? Number(form.fallbackUserId) : null,
          rules: form.rules.filter((r) => r.keyword.trim() && r.userId).map((r) => ({ keyword: r.keyword.trim(), userId: Number(r.userId) })),
        }),
      });
      setForm(saved);
      toast.success("Chat routing saved.");
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-4">
      <div>
        <h2 className="text-sm font-semibold">Chat routing</h2>
        <p className="mt-1 text-xs text-muted-foreground">
          Every chat gets one person: the lead&apos;s owner if available, then your keyword rules, then the
          workspace&apos;s round-robin. If nobody is available it waits in Unassigned.
        </p>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="grid gap-1">
          <Label htmlFor="route-crm">CRM workspace for new chats</Label>
          <select id="route-crm" className={selectClass} value={form.crmId ?? ""} onChange={(e) => set({ crmId: e.target.value || null })}>
            <option value="">Default workspace</option>
            {workspaces.data?.filter((w) => w.active).map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </div>
        <div className="grid gap-1">
          <Label htmlFor="route-closed">When a won or lost customer writes again</Label>
          <select id="route-closed" className={selectClass} value={form.closedLeadRule} onChange={(e) => set({ closedLeadRule: e.target.value as Routing["closedLeadRule"] })}>
            <option value="new">Start a new lead (a new enquiry)</option>
            <option value="reopen">Continue their last lead</option>
          </select>
        </div>
        <div className="grid gap-1 sm:col-span-2">
          <Label htmlFor="route-fallback">Tell this person when a chat waits in Unassigned</Label>
          <select id="route-fallback" className={selectClass} value={form.fallbackUserId ?? ""} onChange={(e) => set({ fallbackUserId: e.target.value || null })}>
            <option value="">Whoever connected the number</option>
            {agents.data?.map((a) => <option key={a.userId} value={a.userId}>{a.name}</option>)}
          </select>
        </div>
      </div>
      <div className="grid gap-4 sm:grid-cols-3">
        {([
          ["slaFirstMinutes", "First reply within (min)", "Shown as overdue and the person is alerted once."],
          ["slaNextMinutes", "Later replies within (min)", "After the first answer, each new customer message."],
          ["reassignMinutes", "Reassign if no reply in (min)", "Goes to the next available person. Leave empty to keep."],
        ] as const).map(([key, label, hint]) => (
          <div key={key} className="grid content-start gap-1">
            <Label htmlFor={`route-${key}`}>{label}</Label>
            <Input
              id={`route-${key}`}
              type="number"
              min={1}
              max={key === "reassignMinutes" ? 1440 : 10080}
              placeholder="Off"
              value={form[key] ?? ""}
              onChange={(e) => set({ [key]: e.target.value ? Number(e.target.value) : null } as Partial<Routing>)}
            />
            <p className="text-[11px] text-muted-foreground">{hint}</p>
          </div>
        ))}
      </div>
      <div className="flex flex-col gap-2">
        <Label>Keyword rules</Label>
        <p className="text-xs text-muted-foreground">
          If a new customer&apos;s message has the word or phrase, the chat goes to that person (when available).
        </p>
        {form.rules.map((rule, i) => (
          <div key={i} className="flex items-center gap-2">
            <Input
              aria-label={`Keyword ${i + 1}`}
              value={rule.keyword}
              maxLength={60}
              placeholder="bulk order"
              className="flex-1"
              onChange={(e) => set({ rules: form.rules.map((r, j) => (j === i ? { ...r, keyword: e.target.value } : r)) })}
            />
            <span className="text-xs text-muted-foreground">→</span>
            <select
              aria-label={`Person for keyword ${i + 1}`}
              className={`${selectClass} flex-1`}
              value={rule.userId}
              onChange={(e) => set({ rules: form.rules.map((r, j) => (j === i ? { ...r, userId: e.target.value } : r)) })}
            >
              <option value="">Choose a person</option>
              {agents.data?.map((a) => <option key={a.userId} value={a.userId}>{a.name}</option>)}
            </select>
            <Button type="button" size="icon" variant="ghost" aria-label="Remove rule" onClick={() => set({ rules: form.rules.filter((_, j) => j !== i) })}>
              <X className="size-3.5" />
            </Button>
          </div>
        ))}
        <Button type="button" size="sm" variant="ghost" className="self-start" disabled={form.rules.length >= 50} onClick={() => set({ rules: [...form.rules, { keyword: "", userId: "" }] })}>
          <Plus className="size-3.5" /> Add a rule
        </Button>
      </div>
      <Button className="self-end" size="sm" disabled={busy} onClick={() => void save()}>
        {busy ? "Saving…" : "Save routing"}
      </Button>
    </section>
  );
}
