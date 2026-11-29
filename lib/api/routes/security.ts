/**
 * Extra API paths the browser may call for two-step sign-in, sessions and the security policy, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const securityRoutes: RegExp[] = [
];
