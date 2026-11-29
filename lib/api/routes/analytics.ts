/**
 * Extra API paths the browser may call for analytics, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const analyticsRoutes: RegExp[] = [
  /^crm\/analytics\/(meta|summary|funnel|pipeline|sources|reps|losses|response|trend|drill|highlights|target|assistant|needs-you)$/,
];
