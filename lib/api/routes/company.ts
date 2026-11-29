/**
 * Extra API paths the browser may call for the company profile and locations, on top of the main
 * allowlist in app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits
 * the same line. Each pattern is matched against the whole path after /api/backend/ (no leading
 * slash). The profile itself (organization/profile) is already in the main list.
 */
export const companyRoutes: RegExp[] = [
  // Offices, warehouses and branches: list and add, then change or remove one by its number.
  /^organization\/locations(\/\d+)?$/,
];
