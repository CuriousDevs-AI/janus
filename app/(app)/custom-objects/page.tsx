"use client";

import { PageHeader } from "@/components/shared/page-header";
import { CustomObjectsSettings } from "@/components/crm/custom-objects/objects-settings";

export default function CustomObjectsPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Custom Objects"
        description="Keep track of things Janus has no page for, such as site visits, machines or shipments: name the record type, choose its fields and who may see or change it. Each one gets its own list under CRM & Sales → Custom records."
      />
      <div className="flex-1 overflow-y-auto px-4 py-2 sm:px-6">
        <CustomObjectsSettings />
      </div>
    </div>
  );
}
