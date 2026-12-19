"use client";

import { useMemo, useState } from "react";
import { toast } from "sonner";
import { Zap } from "lucide-react";
import { api, message } from "@/lib/api/client";
import type { Activity } from "@/lib/api/types";
import { parseQuickAdd, quickDueIso } from "@/lib/crm/quick-add";
import { Button } from "@/components/ui/button";
import { formatDate } from "@/lib/format";

interface CustomerHit { contactId: string; name: string; phone: string | null }

const KIND_WORD = { call: "Call", meeting: "Meeting", email: "Email", task: "Task", note: "Note" } as const;

function whenWords(day: string | null, time: string | null): string {
  if (!day) return "no date";
  const label = formatDate(day, { weekday: "short", day: "numeric", month: "short" });
  if (!time) return label;
  const [h, m] = time.split(":").map(Number);
  return `${label}, ${((h + 11) % 12) + 1}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}

/**
 * One line to plan something: "call @Rahul tomorrow 4pm remind 15m". The preview shows what will be
 * saved before Enter. A call, meeting or email needs a customer (@name); without one it is a task.
 */
export function QuickAddBar({ onAdded }: { onAdded: () => void }) {
  const [line, setLine] = useState("");
  const [busy, setBusy] = useState(false);
  const parsed = useMemo(() => (line.trim() ? parseQuickAdd(line) : null), [line]);

  async function add() {
    if (!parsed || !parsed.subject) return;
    setBusy(true);
    try {
      let contactId: string | null = null;
      if (parsed.customer) {
        const hits = await api<CustomerHit[]>(`/customers?limit=5&q=${encodeURIComponent(parsed.customer)}`);
        const exact = hits.filter((h) => h.name.toLowerCase() === parsed.customer!.toLowerCase());
        const pick = exact.length === 1 ? exact[0] : hits.length === 1 ? hits[0] : null;
        if (!pick) {
          toast.error(
            hits.length
              ? `${hits.length} customers match “${parsed.customer}”. Type more of the name.`
              : `No customer matches “${parsed.customer}”.`,
          );
          return;
        }
        contactId = pick.contactId;
      }
      const kind = contactId ? parsed.kind : "task";
      const dueAt = quickDueIso(parsed);
      const remindAt = dueAt && parsed.remindBefore !== null
        ? new Date(new Date(dueAt).getTime() - parsed.remindBefore * 60000).toISOString()
        : null;
      await api<Activity>("/activities", {
        method: "POST",
        body: JSON.stringify({
          kind,
          subject: parsed.subject,
          contactId,
          dueAt,
          allDay: !!parsed.day && !parsed.time,
          priority: parsed.priority,
          remindAt,
        }),
      });
      toast.success(
        kind !== parsed.kind
          ? `Saved as a task (name a customer with @ to make it a ${parsed.kind})`
          : `${KIND_WORD[kind]} planned for ${whenWords(parsed.day, parsed.time)}`,
      );
      setLine("");
      onAdded();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="px-4 pt-4 md:px-6"
      onSubmit={(e) => { e.preventDefault(); void add(); }}
    >
      <div className="flex items-center gap-2 border border-border bg-surface px-3 focus-within:border-accent">
        <Zap className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <label htmlFor="quick-add" className="sr-only">Quick add</label>
        <input
          id="quick-add"
          value={line}
          onChange={(e) => setLine(e.target.value)}
          maxLength={300}
          autoComplete="off"
          placeholder="Quick add: call @Rahul tomorrow 4pm remind 15m   (press q)"
          className="h-10 min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
        />
        <Button type="submit" size="sm" disabled={busy || !parsed?.subject}>{busy ? "Adding…" : "Add"}</Button>
      </div>
      {parsed?.subject && (
        <p className="mt-1.5 text-xs text-muted-foreground" aria-live="polite">
          <span className="font-medium text-foreground">{KIND_WORD[parsed.customer ? parsed.kind : "task"]}</span>
          {" · "}{parsed.subject}
          {" · "}{whenWords(parsed.day, parsed.time)}
          {parsed.customer && <> · customer “{parsed.customer}”</>}
          {parsed.remindBefore !== null && parsed.day && <> · reminder {parsed.remindBefore >= 60 ? `${parsed.remindBefore / 60} h` : `${parsed.remindBefore} min`} before</>}
          {parsed.priority === "high" && <> · high priority</>}
        </p>
      )}
    </form>
  );
}
