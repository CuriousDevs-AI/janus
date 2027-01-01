/**
 * Extra API paths the browser may call for People and Access (members, roles, teams), on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const peopleRoutes: RegExp[] = [
  // The company's own roles (the main list has /roles), and the permissions a role may hold.
  /^roles\/(\d+|permissions)$/,
  // What someone still has open, before they are switched off.
  /^members\/\d+\/work$/,
  // Field access on CRM records per role (Roles tab), and the signed-in person's own.
  /^field-access(\/(me|\d+))?$/,
];
