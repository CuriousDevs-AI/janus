"use client";

import * as React from "react";
import { useAppStore } from "@/lib/stores/app-store";
import { channelMeta } from "@/lib/status-meta";
import { SectionCard, SettingRow, FieldRow } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useBusinessSettings } from "@/lib/api/use-business-settings";
import type { ChannelType } from "@/lib/types";

const allowedChannelOptions: ChannelType[] = ["website_chat", "email", "whatsapp"];
const models = ["Claude Sonnet 5", "Claude Opus 5", "Claude Haiku 4.5"];

export function AISection() {
  const agents = useAppStore((s) => s.agents);
  const { settings, loading, saving, save } = useBusinessSettings("ai");

  const handoffEnabled = (settings.handoffEnabled as boolean) ?? true;
  const respectHours = (settings.respectHours as boolean) ?? true;
  const channels = (settings.channels as ChannelType[]) ?? ["website_chat", "email", "whatsapp"];
  const discountThreshold = String(settings.discountThreshold ?? "15");
  const refundThreshold = String(settings.refundThreshold ?? "25000");
  const model = (settings.model as string) ?? models[0];
  const defaultAgentId = (settings.defaultAgentId as string) ?? agents[0]?.id ?? "";
  const temperature = String(settings.temperature ?? "0.4");

  function patch(key: string, value: unknown) {
    void save({ ...settings, [key]: value });
  }

  function toggleChannel(channel: ChannelType) {
    const next = channels.includes(channel) ? channels.filter((c) => c !== channel) : [...channels, channel];
    patch("channels", next);
  }

  if (loading) return <SectionCard><p className="text-sm text-muted-foreground">Loading AI settings…</p></SectionCard>;

  return (
    <div className="flex flex-col gap-4">
      <SectionCard title="Global AI policy" description="Rules that apply to every AI agent across the workspace.">
        <SettingRow label="Human handoff enabled" description="Allow AI agents to hand off conversations to a human.">
          <Switch checked={handoffEnabled} onCheckedChange={(v) => patch("handoffEnabled", v)} disabled={saving} />
        </SettingRow>
        <SettingRow label="Respect business hours" description="Pause proactive AI outreach outside working hours.">
          <Switch checked={respectHours} onCheckedChange={(v) => patch("respectHours", v)} disabled={saving} />
        </SettingRow>
        <SettingRow label="Allowed channels" description="Channels AI agents are permitted to operate on.">
          <div className="flex items-center gap-4">
            {allowedChannelOptions.map((c) => (
              <label key={c} className="flex items-center gap-1.5 text-[12px] text-foreground">
                <Checkbox checked={channels.includes(c)} onCheckedChange={() => toggleChannel(c)} disabled={saving} />
                {channelMeta[c].label}
              </label>
            ))}
          </div>
        </SettingRow>
      </SectionCard>

      <SectionCard title="Approval thresholds" description="Actions above these thresholds require human approval.">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FieldRow label="Discount approval threshold (%)">
            <Input
              type="number"
              min={0}
              max={100}
              value={discountThreshold}
              onChange={(e) => patch("discountThreshold", Number(e.target.value))}
              disabled={saving}
            />
          </FieldRow>
          <FieldRow label="Refund approval threshold (₹)">
            <Input
              type="number"
              min={0}
              value={refundThreshold}
              onChange={(e) => patch("refundThreshold", Number(e.target.value))}
              disabled={saving}
            />
          </FieldRow>
        </div>
      </SectionCard>

      <SectionCard title="Model defaults" description="Default model and agent used for new conversations.">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <FieldRow label="Default model">
            <Select value={model} onValueChange={(v) => patch("model", v)} disabled={saving}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {models.map((m) => (
                  <SelectItem key={m} value={m}>
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </FieldRow>
          <FieldRow label="Default agent">
            <Select value={defaultAgentId} onValueChange={(v) => patch("defaultAgentId", v)} disabled={saving}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {agents.map((a) => (
                  <SelectItem key={a.id} value={a.id}>
                    {a.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </FieldRow>
          <FieldRow label="Temperature">
            <Input
              type="number"
              min={0}
              max={1}
              step={0.1}
              value={temperature}
              onChange={(e) => patch("temperature", Number(e.target.value))}
              disabled={saving}
            />
          </FieldRow>
        </div>
      </SectionCard>
    </div>
  );
}
