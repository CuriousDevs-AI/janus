/**
 * Extra API paths the browser may call for Business Management (workspaces, approvals, billing, notes,
 * profile), on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. One file per area, so parallel work never edits the same
 * line. Each pattern is matched against the whole path after /api/backend/ (no leading slash).
 */
export const businessRoutes: RegExp[] = [
  // Changing the sign-in email and the profile photo (the main list only had password and switch).
  /^me\/(change-email|avatar)$/,
  // My notes: your own notes, tasks and reminders.
  /^me\/notes(\/(\d+|import))?$/,
  // Business Settings → Organization Structure, counted on the server.
  /^business\/structure$/,
  // The Owner's export of every record: start one, see how far it has got, download the ZIP.
  /^business\/exports(\/\d+\/file)?$/,
  // Backups & sandbox (Owner only): backups, schedule, download pass and file, restore, jobs,
  // closing a restored copy, sandbox.
  /^business\/backups(\/(schedule|jobs|copies\/\d+\/close|\d+(\/(file|download-pass|restore))?))?$/,
  /^business\/sandbox(\/reset)?$/,
];
