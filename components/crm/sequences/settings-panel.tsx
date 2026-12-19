"use client";

import { useState } from "react";
import { Loader2, Save } from "lucide-react";
import { api, message } from "@/lib/api/client";
import type { SequenceDetail, SequenceOptions, SequenceSettings } from "@/lib/api/sequences-types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { DAYS } from "./format";

const RULES: { key: keyof Omit<SequenceSettings["stopOn"], "stages">; label: string; hint: string }[] = [
  { key: "reply", label: "They reply", hint: "On WhatsApp or email. Out-of-office replies do not count." },
  { key: "meeting", label: "A meeting is booked", hint: "A meeting activity is added for the lead." },
  { key: "dealWon", label: "The deal is won", hint: "" },
  { key: "dealLost", label: "The deal is lost", hint: "" },
  { key: "stageChange", label: "The lead's stage changes", hint: "Any move away from the stage they were in when added." },
];

export function SettingsPanel({ seq, options, manages, onSaved }: { seq: SequenceDetail; options: SequenceOptions; manages: boolean; onSaved: (next: SequenceDetail) => void }) {
  const [name, setName] = useState(seq.name);
  const [description, setDescription] = useState(seq.description);
  const [visibility, setVisibility] = useState(seq.visibility);
  const [settings, setSettings] = useState<SequenceSettings>(seq.settings);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const editable = seq.canEdit;
  const numbers = options.numbers.filter((n) => n.channel === "whatsapp");
  const mailboxes = options.numbers.filter((n) => n.channel === "email");
  const set = (change: Partial<SequenceSettings>) => {
    setDone(false);
    setSettings((s) => ({ ...s, ...change }));
  };

  async function save() {
    if (settings.windowEnd <= settings.windowStart) {
      setError("The send window must end after it starts.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const next = await api<SequenceDetail>(`/sequences/${seq.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: name.trim(),
          description,
          visibility,
          settings: {
            timezone: settings.timezone,
            windowStart: settings.windowStart,
            windowEnd: settings.windowEnd,
            days: settings.days,
            businessDaysOnly: settings.businessDaysOnly,
            stopOn: settings.stopOn,
            whatsappNumberId: settings.whatsappNumberId,
            mailboxId: settings.mailboxId,
          },
        }),
      });
      setDone(true);
      onSaved(next);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      className="flex max-w-3xl flex-col gap-6"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <fieldset disabled={!editable} className="flex flex-col gap-6">
        <section className="flex flex-col gap-3">
          <h2 className="text-[14px] font-semibold">About</h2>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="s-name">Name</Label>
            <Input id="s-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} required />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="s-desc">What it is for</Label>
            <Textarea id="s-desc" rows={2} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label>Who can use it</Label>
            <Select value={visibility} onValueChange={(v) => setVisibility(v as typeof visibility)} disabled={!manages}>
              <SelectTrigger className="sm:w-72"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="company">The whole team</SelectItem>
                <SelectItem value="private">Only its owner</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </section>

        <section className="flex flex-col gap-3">
          <h2 className="text-[14px] font-semibold">When messages go out</h2>
          <div className="flex flex-wrap items-end gap-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="s-start">From</Label>
              <Input id="s-start" type="time" value={settings.windowStart} onChange={(e) => set({ windowStart: e.target.value })} className="w-32" />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="s-end">Until</Label>
              <Input id="s-end" type="time" value={settings.windowEnd} onChange={(e) => set({ windowEnd: e.target.value })} className="w-32" />
            </div>
            <p className="pb-2 text-xs text-muted-foreground">{settings.timezone === "Asia/Kolkata" ? "India time (IST)" : settings.timezone}</p>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label>On these days</Label>
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Working days">
              {DAYS.map((day, i) => {
                const on = settings.days.includes(i);
                return (
                  <button
                    key={day}
                    type="button"
                    aria-pressed={on}
                    onClick={() => set({ days: on ? settings.days.filter((d) => d !== i) : [...settings.days, i].sort() })}
                    disabled={!editable || (on && settings.days.length === 1)}
                    className={cn("min-w-11 border px-2.5 py-1.5 text-xs font-medium", on ? "border-accent bg-accent-muted text-accent" : "border-border text-muted-foreground hover:bg-surface-2")}
                  >
                    {day}
                  </button>
                );
              })}
            </div>
          </div>
          <label className="flex items-start gap-2 text-[13px]">
            <Checkbox checked={settings.businessDaysOnly} onCheckedChange={(v) => set({ businessDaysOnly: Boolean(v) })} />
            <span>
              Count waits in working days
              <span className="block text-xs text-muted-foreground">“Wait 1 day” after Saturday means Monday when Sunday is off.</span>
            </span>
          </label>
        </section>

        <section className="flex flex-col gap-3">
          <h2 className="text-[14px] font-semibold">Send from</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label>WhatsApp number</Label>
              <Select value={settings.whatsappNumberId ?? "default"} onValueChange={(v) => set({ whatsappNumberId: v === "default" ? null : v })}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">The company&apos;s default number</SelectItem>
                  {numbers.map((n) => (
                    <SelectItem key={n.id} value={n.id}>{n.label}{n.connected ? "" : " (not connected)"}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {numbers.length === 0 && <p className="text-xs text-muted-foreground">No WhatsApp number is connected yet (Customer chats).</p>}
            </div>
            <div className="flex flex-col gap-1.5">
              <Label>Mailbox</Label>
              <Select value={settings.mailboxId ?? "default"} onValueChange={(v) => set({ mailboxId: v === "default" ? null : v })}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">The company&apos;s default mailbox</SelectItem>
                  {mailboxes.map((n) => (
                    <SelectItem key={n.id} value={n.id}>{n.label}{n.connected ? "" : " (not connected)"}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {mailboxes.length === 0 && <p className="text-xs text-muted-foreground">No mailbox is connected yet (Customer chats).</p>}
            </div>
          </div>
          <p className="text-xs text-muted-foreground">Messages go out as the lead&apos;s owner; calls and tasks are theirs too.</p>
        </section>

        <section className="flex flex-col gap-3">
          <h2 className="text-[14px] font-semibold">Stop for a person when</h2>
          <p className="text-xs text-muted-foreground">Always: they send STOP, unsubscribe, an email bounces, or they are marked do not contact.</p>
          {RULES.map((rule) => (
            <label key={rule.key} className="flex items-start gap-2 text-[13px]">
              <Checkbox checked={settings.stopOn[rule.key]} onCheckedChange={(v) => set({ stopOn: { ...settings.stopOn, [rule.key]: Boolean(v) } })} />
              <span>
                {rule.label}
                {rule.hint && <span className="block text-xs text-muted-foreground">{rule.hint}</span>}
              </span>
            </label>
          ))}
          {options.stages.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <Label>Or the lead reaches one of these stages</Label>
              <div className="flex flex-wrap gap-1.5">
                {options.stages
                  .filter((s) => s.key !== "won" && s.key !== "lost")
                  .map((stage) => {
                    const on = settings.stopOn.stages.includes(stage.key);
                    return (
                      <button
                        key={stage.key}
                        type="button"
                        aria-pressed={on}
                        disabled={!editable}
                        onClick={() => set({ stopOn: { ...settings.stopOn, stages: on ? settings.stopOn.stages.filter((k) => k !== stage.key) : [...settings.stopOn.stages, stage.key] } })}
                        className={cn("border px-2.5 py-1 text-xs", on ? "border-accent bg-accent-muted text-accent" : "border-border text-muted-foreground hover:bg-surface-2")}
                      >
                        {stage.label}
                      </button>
                    );
                  })}
              </div>
            </div>
          )}
        </section>
      </fieldset>
      {editable && (
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={busy}>
            {busy ? <Loader2 className="animate-spin" /> : <Save />}
            {busy ? "Saving…" : "Save settings"}
          </Button>
          {done && <p className="text-xs text-success" role="status">Saved.</p>}
          {error && <p role="alert" className="text-xs text-danger">{error}</p>}
        </div>
      )}
    </form>
  );
}
