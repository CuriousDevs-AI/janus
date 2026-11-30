import { redirect } from "next/navigation";
import { isWorkspaceId } from "@/lib/workspace-config";

/**
 * There is no page per agent: every agent (the ones you set up, and the built-in scheduled ones) is
 * edited, switched on and off, and has its run log on AI Agents itself. An old or typed link goes
 * to that list, in the workspace it came from, or in CRM & Sales when it names none.
 */
export default async function AgentDetailPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const workspace = (await searchParams).workspace;
  redirect(`/agents?workspace=${typeof workspace === "string" && isWorkspaceId(workspace) ? workspace : "crm-sales"}`);
}
