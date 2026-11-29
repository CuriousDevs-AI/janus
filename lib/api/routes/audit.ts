/**
 * Extra API paths the browser may call for the audit log, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const auditRoutes: RegExp[] = [
  // The filtered trail as CSV (sent as JSON holding the file), and how long the trail is kept.
  /^audit\/(export|settings)$/,
];
