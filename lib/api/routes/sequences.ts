/**
 * Extra API paths the browser may call for sequences, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const sequencesRoutes: RegExp[] = [
  /^sequences\/(options|queue)$/,
  /^sequences\/\d+\/(steps|activate|pause|resume|archive|duplicate|preview|enrollments|report)$/,
  /^sequence-enrollments\/bulk$/,
  /^sequence-tasks\/\d+\/outcome$/,
  /^leads\/\d+\/sequences$/,
];
