import { redirect } from "next/navigation";

/**
 * There is no page per agent: Janus's AI agents are the scheduled reports listed on AI Agents,
 * each set up and previewed there. An old or typed link goes to that list, in its workspace.
 */
export default async function AgentDetailPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const workspace = (await searchParams).workspace;
  redirect(typeof workspace === "string" && /^[\w-]{1,40}$/.test(workspace) ? `/agents?workspace=${workspace}` : "/agents");
}
