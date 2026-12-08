import { notFound, redirect } from "next/navigation";

/** Business Management's pages by their old /business/<name> addresses (still in bookmarks and
 * forwarded links), sent on to where each page lives now. Whoever may not open one is told why there. */
const MOVED: Record<string, string> = {
  overview: "/settings?tab=workspace&view=overview&workspace=business",
  people: "/settings?tab=team&workspace=business",
  workspaces: "/settings?tab=workspace&view=workspaces&workspace=business",
  profile: "/settings?tab=workspace&view=profile&workspace=business",
  settings: "/settings?tab=workspace&view=settings&workspace=business",
  reports: "/analytics?workspace=business",
  approvals: "/approvals?workspace=business",
  audit: "/audit?workspace=business",
  "audit-logs": "/audit?workspace=business",
};

export default async function OldBusinessPage({ params }: { params: Promise<{ page: string }> }) {
  const target = MOVED[(await params).page];
  if (!target) notFound();
  redirect(target);
}
