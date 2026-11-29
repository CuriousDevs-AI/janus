"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { toast } from "sonner";
import { SectionCard, SettingRow } from "@/components/settings/section-ui";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import type { KnowledgeSources } from "@/lib/api/knowledge-types";

/** Whether new knowledge waits for approval before AI uses it. The API reads this when a source
 * is added (janus_api/knowledge/service.py, require_review); people who manage knowledge change it. */
export function KnowledgeSection() {
  const knowledge = useApi<KnowledgeSources>("/knowledge/sources");
  const [saving, setSaving] = React.useState(false);
  const limits = knowledge.data?.limits;

  const change = async (requireReview: boolean) => {
    setSaving(true);
    try {
      await api("/knowledge/settings", { method: "PUT", body: JSON.stringify({ requireReview }) });
      toast.success(requireReview ? "New sources now wait for review before AI uses them." : "AI uses new sources as soon as they are ready.");
      knowledge.reload();
    } catch (error) { toast.error(message(error)); } finally { setSaving(false); }
  };

  if (knowledge.loading && !limits) return <SectionCard><p className="text-sm text-muted-foreground">Loading knowledge settings…</p></SectionCard>;

  return (
    <div className="flex flex-col gap-4">
      <SectionCard title="Knowledge" description="What AI may answer from: your price lists, policies, FAQs and website pages.">
        {knowledge.error && <p role="alert" className="text-sm text-danger">Knowledge settings could not be read: {knowledge.error}</p>}
        {limits && <SettingRow label="Review new sources before AI uses them" description={`A new or replaced file, page, text or fact is read at once but used only after someone who manages knowledge approves it on the Knowledge page. Off: AI uses it as soon as it is ready.${limits.canManage ? "" : " Only people who manage knowledge can change this."}`}>
          <Switch checked={limits.requireReview} onCheckedChange={(value) => void change(value)} disabled={saving || !limits.canManage} aria-label="Review new sources before AI uses them" />
        </SettingRow>}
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
