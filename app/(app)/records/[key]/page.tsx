"use client";

import { use } from "react";
import { RecordsList } from "@/components/crm/custom-objects/records-list";

/** One custom object's records (CRM & Sales → Custom records). */
export default function Page({ params }: { params: Promise<{ key: string }> }) {
  const { key } = use(params);
  return <RecordsList key={key} objectKey={key} />;
}
