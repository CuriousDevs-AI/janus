"use client";

import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { useBusinessSettings } from "@/lib/api/use-business-settings";

export function AutomationSection() {
  const { settings, loading, saving, save } = useBusinessSettings("automation");

  const aiCanTrigger = (settings.aiCanTrigger as boolean) ?? true;
  const requireApproval = (settings.requireApproval as boolean) ?? true;

  function patch(key: string, value: boolean) {
    void save({ ...settings, [key]: value });
  }

  if (loading) return <SectionCard><p className="text-sm text-muted-foreground">Loading automation settings…</p></SectionCard>;

  return (
    <div className="flex flex-col gap-4">
      <SectionCard title="Automation policy" description="Controls what AI agents are allowed to automate without a human in the loop.">
        <SettingRow label="Allow AI to trigger automations automatically" description="AI agents may start a workflow without an explicit human request.">
          <Switch checked={aiCanTrigger} onCheckedChange={(v) => patch("aiCanTrigger", v)} disabled={saving} />
        </SettingRow>
        <SettingRow label="Require approval for high-risk automation actions" description="Automations that touch billing, contracts or deletions pause for approval.">
          <Switch checked={requireApproval} onCheckedChange={(v) => patch("requireApproval", v)} disabled={saving} />
        </SettingRow>
      </SectionCard>

      <SectionCard>
        <div className="flex items-center justify-between gap-4">
          <div>
            <p className="text-[13px] font-medium text-foreground">Manage automations</p>
            <p className="text-[11.5px] text-muted-foreground">Build and monitor workflows that run across leads, deals and tickets.</p>
          </div>
          <Button variant="secondary" size="sm" asChild>
            <Link href="/automations">
              Go to Automations
              <ArrowRight className="size-3.5" />
            </Link>
          </Button>
        </div>
      </SectionCard>
    </div>
  );
}
