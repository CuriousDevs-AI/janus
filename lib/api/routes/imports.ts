/**
 * API paths for Business Management → Plugins → Bring your data (the guided importer and CRM
 * migrations), on top of the main allowlist in app/api/backend/[...path]/route.ts. The OAuth
 * callback is not here: the provider redirects the browser to the API origin itself.
 */
export const importsRoutes: RegExp[] = [
  /^imports$/,
  /^imports\/(catalog|connections)$/,
  /^imports\/connections\/leadsquared$/,
  /^imports\/connections\/\d+\/(fetch|disconnect)$/,
  /^imports\/oauth\/(zoho_crm|hubspot)\/start$/,
  /^imports\/\d+$/,
  /^imports\/\d+\/(start|cancel|undo|issues|errors)$/,
];
