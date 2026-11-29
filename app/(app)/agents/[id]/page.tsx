import { redirect } from "next/navigation";
import { isWorkspaceId } from "@/lib/workspace-config";

/**
 * There is no page per agent: Janus's AI agents are the scheduled reports listed on AI Agents,
 * each set up and previewed there. An old or typed link goes to that list, in the workspace it
 * came from, or in CRM & Sales (where the Sales Morning Agent lives) when it names none.
 */
export default async function AgentDetailPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const workspace = (await searchParams).workspace;
  redirect(`/agents?workspace=${typeof workspace === "string" && isWorkspaceId(workspace) ? workspace : "crm-sales"}`);
}
