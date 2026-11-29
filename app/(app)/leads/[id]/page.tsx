"use client";

import { use } from "react";
import { LeadDetailView } from "@/components/crm/lead-detail-view";

/** One lead in full; the Leads list's drawer shows the same LeadDetailView in one column. */
export default function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <LeadDetailView leadId={id} variant="page" />;
}
