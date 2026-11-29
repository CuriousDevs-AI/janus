"use client";

import { PageHeader } from "@/components/shared/page-header";
import { DuplicateDetector } from "@/components/crm/duplicate-detector";

export default function DuplicatesPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Duplicate customers"
        description="Customers who look like one person. Keep one and everything on the other moves to it."
      />
      <div className="flex-1 overflow-y-auto px-4 py-2 sm:px-6">
        <DuplicateDetector />
      </div>
    </div>
  );
}
