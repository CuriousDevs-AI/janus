"use client";
import { useState } from "react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { AlertSettings, Plugin, PluginConnection } from "@/lib/api/plugins-types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** Slack and Microsoft Teams: messages in a channel (backend plugins/alerts.py). */
export const ALERTS = new Set(["slack", "microsoft_teams"]);

const EVENTS: [string, string][] = [
  ["lead.created", "A lead is added"],
  ["lead.stage_changed", "A lead moves to another stage"],
  ["lead.updated", "A lead's details are changed"],
  ["deal.stage_changed", "A deal moves to another stage"],
  ["deal.won", "A deal is won"],
  ["deal.lost", "A deal is lost"],
  ["quote.accepted", "A customer accepts a quote"],
  ["customer.created", "A new customer is added"],
  ["task.completed", "A task or activity is marked done"],
];

function EventChoices({ value, onChange }: { value: string[]; onChange: (events: string[]) => void }) {
  return (
    <fieldset className="grid gap-1.5">
      <legend className="mb-1.5 text-xs font-medium">Send a message when</legend>
      <div className="grid gap-1.5 sm:grid-cols-2">
        {EVENTS.map(([id, words]) => (
          <label key={id} className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              className="size-3.5 accent-accent"
              checked={value.includes(id)}
              onChange={(e) => onChange(e.target.checked ? [...value, id] : value.filter((v) => v !== id))}
            />
            {words}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function AlertConnect({ plugin, onConnected }: { plugin: Plugin; onConnected: () => void }) {
  const [label, setLabel] = useState("");
  const [url, setUrl] = useState("");
  const [events, setEvents] = useState(["lead.created", "deal.won"]);
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const made = await api<PluginConnection>("/plugins/alerts", {
        method: "POST",
        body: JSON.stringify({ plugin: plugin.key, label: label.trim() || plugin.name, url: url.trim(), events }),
      });
      setLabel("");
      setUrl("");
      toast.success(`${made.label} is connected. A hello is in the channel.`);
      onConnected();
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3 border border-border p-3">
      {plugin.fields.map((field) => (
        <div key={field.key} className="grid gap-1.5">
          <Label htmlFor={`alert-${field.key}`}>{field.label}</Label>
          {field.key === "url" ? (
            <Input id="alert-url" type="password" autoComplete="off" required minLength={8} maxLength={2000} value={url} onChange={(e) => setUrl(e.target.value)} />
          ) : (
            <Input id={`alert-${field.key}`} maxLength={120} value={label} placeholder={field.placeholder} onChange={(e) => setLabel(e.target.value)} />
          )}
          {field.help && <p className="text-[11px] text-muted-foreground">{field.help}</p>}
        </div>
      ))}
      <EventChoices value={events} onChange={setEvents} />
      <Button className="self-start" disabled={busy || events.length === 0}>{busy ? "Checking…" : `Connect ${plugin.name}`}</Button>
    </form>
  );
}

/** Which alerts a connected channel gets. */
export function AlertEvents({ connectionId }: { connectionId: string }) {
  const path = `/plugins/connections/${connectionId}/alerts`;
  const settings = useApi<AlertSettings>(path);
  const [draft, setDraft] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  if (settings.error) return <p role="alert" className="text-xs text-danger">{settings.error}</p>;
  if (!settings.data) return <p role="status" className="text-xs text-muted-foreground">Loading…</p>;
  const events = draft ?? settings.data.events;

  async function save() {
    setBusy(true);
    try {
      await api(path, { method: "PUT", body: JSON.stringify({ events }) });
      toast.success("Alerts saved.");
      settings.reload();
      setDraft(null);
    } catch (error) {
      toast.error(message(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <EventChoices value={events} onChange={setDraft} />
      {draft && <Button size="sm" className="self-start" disabled={busy || events.length === 0} onClick={() => void save()}>{busy ? "Saving…" : "Save alerts"}</Button>}
    </div>
  );
}
