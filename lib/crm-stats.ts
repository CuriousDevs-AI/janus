// The CRM's sales, source, support and AI figures are read from /v1/crm/analytics (Sales
// Analytics); the made-up sample figures that used to live here are gone. What is left is the
// automation sample, which belongs to the Automations work and is not shown on any page.
export const automationStats = {
  totalRuns30d: 132,
  successRate: 95.4,
  failedRuns30d: 6,
  approvalsTriggered30d: 14,
};

export function buildCrmStats() {
  return { automationStats };
}
