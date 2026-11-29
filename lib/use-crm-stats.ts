"use client";

import { buildCrmStats } from "@/lib/crm-stats";

/** What is left of the old sample figures: the automation sample (see lib/crm-stats.ts). */
export function useCrmStats() {
  return buildCrmStats();
}
