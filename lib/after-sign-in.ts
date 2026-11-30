import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { Me } from "@/lib/api/types";
import { PORTFOLIO_ROLES, homeForPermissions, managesBusiness } from "@/lib/access";

/** Where someone lands once signed in (by password, two-step code or single sign-on). */
export async function afterSignIn(replace: (href: string) => void) {
  try {
    const me = await api<Me>("/me");
    if (!me.user.email_verified_at) {
      replace(`/verify-email?email=${encodeURIComponent(me.user.email)}`);
      return;
    }
    // Someone who owns or oversees two or more companies starts on the Portfolio, across them;
    // a single new company still starts on its own setup.
    const overseen = me.tenants.filter((item) => item.status === "active" && PORTFOLIO_ROLES.includes(item.role));
    if (overseen.length >= 2) {
      replace("/portfolio?view=overview");
      return;
    }
    if (!managesBusiness(me.permissions)) {
      replace(homeForPermissions(me.permissions));
      return;
    }
    try {
      const setup = await api<{ setupCompleted: boolean; completedSteps?: string[] }>("/business/setup");
      const allStepIds = ["business_details", "workspaces", "members", "team_chat", "data_connections"];
      const done = setup.setupCompleted || allStepIds.every((s) => (setup.completedSteps ?? []).includes(s));
      replace(done ? "/settings?tab=workspace&view=overview&workspace=business" : "/portfolio?view=companies");
    } catch {
      replace("/leads");
    }
  } catch (error) {
    toast.error(message(error));
  }
}

/** The random key this browser keeps while it is away at the company's identity provider. */
export const SSO_BROWSER_KEY = "janus.sso.browserKey";
