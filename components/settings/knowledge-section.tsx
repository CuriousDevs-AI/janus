"use client";

import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { useBusinessSettings } from "@/lib/api/use-business-settings";

/** Whether new knowledge waits for approval before AI uses it. The API reads this setting when a
 * source is added (janus_api/knowledge/service.py, require_review). */
export function KnowledgeSection() {
  const { settings, loading, saving, save } = useBusinessSettings("knowledge");
  const requireReview = (settings.requireReview as boolean) ?? false;

  if (loading) return <SectionCard><p className="text-sm text-muted-foreground">Loading knowledge settings…</p></SectionCard>;

  return (
    <div className="flex flex-col gap-4">
      <SectionCard title="Knowledge" description="What AI may answer from: your price lists, policies, FAQs and website pages.">
        <SettingRow label="Review new sources before AI uses them" description="A new or replaced file, page, text or fact is read at once but used only after someone who manages knowledge approves it on the Knowledge page. Off: AI uses it as soon as it is ready.">
          <Switch checked={requireReview} onCheckedChange={(value) => void save({ ...Object.fromEntries(Object.entries(settings).filter(([key]) => key !== "autoPublish")), requireReview: value })} disabled={saving} aria-label="Review new sources before AI uses them" />
        </SettingRow>
      </SectionCard>

      <SectionCard>
        <div className="flex items-center justify-between gap-4">
          <div>
            <p className="text-[13px] font-medium text-foreground">Manage knowledge</p>
            <p className="text-[11.5px] text-muted-foreground">Add files, web pages, text and facts, see what AI uses, and test a question.</p>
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
