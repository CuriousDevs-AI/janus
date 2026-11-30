"use client";

import { PageHeader } from "@/components/shared/page-header";
import { CallInsights } from "@/components/calls/call-insights";

export default function CallInsightsPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Call Insights"
        description="How your team's calls are going: calls, connect rate, talk time and the words customers use, from your call provider and transcribed recordings. Reps see their own calls."
      />
      <div className="flex-1 overflow-y-auto px-4 py-2 sm:px-6">
        <CallInsights />
      </div>
    </div>
  );
}
