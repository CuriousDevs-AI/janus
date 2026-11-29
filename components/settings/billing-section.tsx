"use client";

import { PageHeader } from "@/components/shared/page-header";
import { Plan } from "@/features/portfolio/components/plan";

/**
 * Plan & billing in Business Management: the same account plan the Portfolio shows (one plan per
 * Owner's login, covering every company they own), read from the billing service with its seats,
 * next renewal and invoices in place. Whether payments are connected is said on the page.
 */
export function BillingSection() {
  return <div className="mx-auto flex w-full max-w-[1200px] flex-col pb-10">
    <PageHeader title="Plan & billing" description="The plan, the seats it holds, when it renews and its invoices. One plan covers every company its Owner owns." />
    <div className="flex flex-col gap-5 px-6"><Plan /></div>
  </div>;
}
