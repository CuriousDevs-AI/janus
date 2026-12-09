"use client";

import Link from "next/link";
import { Lock } from "lucide-react";
import { useSession } from "@/components/auth/session-provider";
import { EmptyState } from "@/components/shared/empty-state";
import { Button } from "@/components/ui/button";

/** The plan that unlocks a feature (a key of the server's billing.plans.ENTITLEMENTS), or null when
 * the company's plan includes it. */
export function usePlanLock(key: string): string | null {
  return useSession().locked?.[key] ?? null;
}

/** What to do about a locked feature: the Owner upgrades, anyone else asks the Owner. */
export function UpgradeAction({ plan, size = "sm" }: { plan: string; size?: "sm" | "default" }) {
  const owner = useSession().role === "owner";
  if (!owner) return <span className="text-xs text-muted-foreground">Ask the Owner to upgrade to {plan}.</span>;
  return <Button asChild size={size} variant="outline"><Link href="/portfolio?view=billing">Upgrade to {plan}</Link></Button>;
}

/** A whole view the plan does not include, in place of the view. */
export function PlanLocked({ what, plan }: { what: string; plan: string }) {
  return <EmptyState icon={Lock} title={`${what} is in the ${plan} plan`} description="Your records are kept as they are. An Owner chooses the plan, in Portfolio, Plan and billing." action={<UpgradeAction plan={plan} size="default" />} />;
}
