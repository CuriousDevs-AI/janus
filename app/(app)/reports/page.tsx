"use client";

import { Suspense } from "react";
import { ReportBuilder } from "@/components/reports/report-builder";

/** CRM & Sales → Reports: build, save, share, email, download and print your own reports. */
export default function ReportsPage() {
  return <Suspense fallback={<p role="status" className="px-6 py-6 text-sm text-muted-foreground">Loading reports…</p>}><ReportBuilder /></Suspense>;
}
