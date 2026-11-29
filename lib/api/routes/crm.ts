/**
 * Extra API paths the browser may call for CRM & Sales, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. Each pattern is matched against the whole path after
 * /api/backend/ (no leading slash). Append new CRM paths here.
 */
export const crmRoutes: RegExp[] = [
  // The product catalogue's header counts, and switching many products on or off in one request.
  /^products\/(summary|bulk-active)$/,
];
