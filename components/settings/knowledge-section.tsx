"use client";

import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { useBusinessSettings } from "@/lib/api/use-business-settings";

export function KnowledgeSection() {
  const { settings, loading, saving, save } = useBusinessSettings("knowledge");

  const autoPublish = (settings.autoPublish as boolean) ?? false;
  const requireReview = (settings.requireReview as boolean) ?? true;

  function patch(key: string, value: boolean) {
    const next = { ...settings, [key]: value };
    if (key === "autoPublish" && value) next.requireReview = false;
    if (key === "requireReview" && value) next.autoPublish = false;
    void save(next);
  }

  if (loading) return <SectionCard><p className="text-sm text-muted-foreground">Loading knowledge settings…</p></SectionCard>;

  return (
    <div className="flex flex-col gap-4">
      <SectionCard title="Knowledge base" description="Controls how new documents enter the AI's knowledge base.">
        <SettingRow label="Auto-publish new documents" description="Skip manual review for newly uploaded documents.">
          <Switch checked={autoPublish} onCheckedChange={(v) => patch("autoPublish", v)} disabled={saving} />
        </SettingRow>
        <SettingRow label="Require review before publishing" description="A team member must approve a document before AI agents can use it.">
          <Switch checked={requireReview} onCheckedChange={(v) => patch("requireReview", v)} disabled={saving} />
        </SettingRow>
      </SectionCard>

      <SectionCard>
        <div className="flex items-center justify-between gap-4">
          <div>
            <p className="text-[13px] font-medium text-foreground">Manage documents</p>
            <p className="text-[11.5px] text-muted-foreground">Upload, version and audit the documents AI agents retrieve from.</p>
          </div>
          <Button variant="secondary" size="sm" asChild>
            <Link href="/knowledge">
              Go to Knowledge
              <ArrowRight className="size-3.5" />
            </Link>
          </Button>
        </div>
      </SectionCard>
    </div>
  );
}
