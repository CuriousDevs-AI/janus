"use client";

import { use } from "react";
import { RecordDetail } from "@/components/crm/custom-objects/record-detail";

/** One custom record in full. */
export default function Page({ params }: { params: Promise<{ key: string; id: string }> }) {
  const { key, id } = use(params);
  return <RecordDetail key={`${key}:${id}`} objectKey={key} recordId={id} />;
}
