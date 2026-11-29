"use client";

import { use } from "react";
import { DealDetail } from "@/components/crm/deals/deal-detail";

/** One deal in full; the Deals board's drawer shows the same DealDetail in one column. */
export default function DealPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <DealDetail dealId={id} variant="page" />;
}
