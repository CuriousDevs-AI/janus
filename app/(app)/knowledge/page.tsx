"use client";
import { Suspense } from "react";
import { SourcesPage } from "@/components/knowledge/sources-page";

export default function Page() {
  return <Suspense fallback={<p className="px-6 py-10 text-sm text-muted-foreground">Reading your knowledge…</p>}><SourcesPage /></Suspense>;
}
