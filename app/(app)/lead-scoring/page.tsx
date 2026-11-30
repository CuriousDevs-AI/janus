"use client";

import { PageHeader } from "@/components/shared/page-header";
import { LeadScoringSettings } from "@/components/crm/lead-scoring/lead-scoring-settings";

export default function LeadScoringPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Lead Scoring"
        description="Decide which leads are Hot, Warm or Cold: points for what you know and what they did, a model learned from the leads you won and lost, or both. Each CRM can score its own way."
      />
      <div className="flex-1 overflow-y-auto px-4 py-2 sm:px-6">
        <LeadScoringSettings />
      </div>
    </div>
  );
}
