import type { VariantProps } from "class-variance-authority";
import type { badgeVariants } from "@/components/ui/badge";
import type { Automation, AutomationRun } from "@/lib/types";

type BadgeTone = NonNullable<VariantProps<typeof badgeVariants>["variant"]>;

export const automationStatusMeta: Record<Automation["status"], { label: string; tone: BadgeTone }> = {
  active: { label: "Active", tone: "success" },
  disabled: { label: "Disabled", tone: "neutral" },
  draft: { label: "Draft", tone: "warning" },
};

export const automationRunStatusMeta: Record<AutomationRun["status"], { label: string; tone: BadgeTone }> = {
  success: { label: "Success", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  running: { label: "Running", tone: "accent" },
  waiting: { label: "Waiting", tone: "warning" },
};

/** The workflows' module for a workspace in the menu ("crm-sales" → "crm_sales"); null in
 * Business Management and the Portfolio, which see every workflow. */
export function workflowModule(workspaceId: string): string | null {
  if (workspaceId === "business" || workspaceId === "portfolio") return null;
  return workspaceId === "team-chat" ? "communication" : workspaceId.replaceAll("-", "_");
}

/** How a new workflow in a workspace starts until its maker picks: the workspace's most common event. */
export const firstTrigger: Record<string, string> = {
  crm_sales: "lead_created",
  customer_support: "ticket_created",
  finance_accounting: "spend_requested",
};
