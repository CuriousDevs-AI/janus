"use client";
import * as React from "react";
import { LiveAuditLog } from "@/components/business/audit-log";

export default function Page() {
  // The log reads ?area= to open on one area, which needs a Suspense boundary.
  return <React.Suspense fallback={<div className="min-h-full bg-background" />}><LiveAuditLog /></React.Suspense>;
}
