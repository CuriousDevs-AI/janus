"use client";
import { Suspense, use } from "react";
import { SourceDetail } from "@/components/knowledge/source-detail";

export default function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <Suspense fallback={<p className="px-6 py-10 text-sm text-muted-foreground">Reading this source…</p>}><SourceDetail id={id} /></Suspense>;
}
