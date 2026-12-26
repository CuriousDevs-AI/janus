"use client";
import { useSession } from "@/components/auth/session-provider";
import { useApi } from "@/lib/api/use-api";
import { setupHolds } from "./setup-steps";

/** Whether an unfinished setup sends this person back from the workspaces' pages, so links to them are not offered. */
export function useSetupHeld() {
  const { role } = useSession();
  const setup = useApi<{ completedSteps: string[]; setupCompleted: boolean }>(role === "owner" ? "/business/setup" : null);
  return setupHolds(role, setup.data);
}
