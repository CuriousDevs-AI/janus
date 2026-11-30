"use client";

import { PageHeader } from "@/components/shared/page-header";
import { PageLayoutEditor } from "@/components/crm/custom-objects/layout-editor";

export default function PageLayoutsPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Page Layouts"
        description="Group your own fields into named sections and put them in the order your team reads them. Lead, deal and customer pages, and every custom record's page and form, follow the layout; until you change one, pages stay as they are."
      />
      <div className="flex-1 overflow-y-auto px-4 py-2 sm:px-6">
        <PageLayoutEditor />
      </div>
    </div>
  );
}
