"use client";

import { PageHeader } from "@/components/shared/page-header";
import { PageLayoutEditor } from "@/components/crm/custom-objects/layout-editor";

export default function PageLayoutsPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Page Layouts"
        description="Group fields into named sections and put them in the order your team reads them: your own custom fields and, on leads, deals and customers, Janus's built-in ones such as phone, GSTIN or expected close, which you can also hide from the page. Record pages and their edit forms follow the layout; until you change one, pages stay as they are."
      />
      <div className="flex-1 overflow-y-auto px-4 py-2 sm:px-6">
        <PageLayoutEditor />
      </div>
    </div>
  );
}
