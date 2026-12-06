/**
 * Extra API paths the browser may call for CRM & Sales, on top of the main allowlist in
 * app/api/backend/[...path]/route.ts. Each pattern is matched against the whole path after
 * /api/backend/ (no leading slash). Append new CRM paths here.
 */
export const crmRoutes: RegExp[] = [
  // Notifications: the list, the bell's unread summary, mark one or all read.
  /^notifications(\/(unread|read-all|preferences|company-defaults|\d{1,18}\/read))?$/,
  // Links on a lead, deal or customer (kept with its files), and a deal's notes from every record.
  /^attachments\/(customer|lead|deal|contact)\/\d+\/links$/,
  /^deals\/\d+\/notes$/,
  // The product catalogue's header counts, and switching many products on or off in one request.
  /^products\/(summary|bulk-active)$/,
  // Every list exports with its filters; deals board totals per stage; bulk changes.
  /^crm\/exports\/(leads|deals|customers|activities|quotes)$/,
  /^deals\/(board|bulk)$/,
  /^contacts\/bulk-(assign|stage|tag)$/,
  /^crm\/views(\/\d+)?$/,
  // CRM & Sales → Reports: the field catalog, the live preview, chat reports opened here, and saved
  // reports (duplicate, run, email schedule, pin to the CRM Overview), and the report as a CSV or PDF.
  /^crm\/report-builder\/(catalog|run|from-chat|export|reports(\/\d{1,18}(\/(duplicate|run|schedule|pin))?)?)$/,
  // Janus Intelligence's proposed changes: the person's own list (?ids= / ?status=), approve, cancel.
  /^ai\/actions(\/\d{1,18}\/(approve|reject))?$/,
  // Janus Intelligence on one lead, deal or customer: its brief, drafts, a task or logged
  // message to approve, and questions about it.
  /^crm\/ai\/records\/(lead|deal|customer)\/\d{1,18}\/(brief|draft|task|log|ask)$/,
];

/** CRM list exports, passed through to the browser as files rather than JSON. */
export const crmDownloads: RegExp[] = [
  /^crm\/exports\/(leads|deals|customers|activities|quotes)$/,
  // Sent as a POST, as the report being looked at may not be saved yet (its definition is the body).
  /^crm\/report-builder\/export$/,
];
