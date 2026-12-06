/**
 * CRM custom objects and page layouts (backend/janus_api/crm/custom_objects_router.py): the
 * company's own record types, their records, records linked to a lead, deal or customer, the
 * lookup picker's search, and how fields are arranged on each record type's page.
 */
export const customObjectRoutes: RegExp[] = [
  /^custom-objects(\/manage(\/removed)?)?$/,
  /^custom-objects\/[a-z][a-z0-9_]{0,39}\/(restore|purge)$/,
  /^custom-objects\/[a-z][a-z0-9_]{0,39}(\/records(\/(export|\d{1,18}))?)?$/,
  /^custom-records\/related\/(lead|deal|customer|record)\/\d{1,18}$/,
  /^custom-records\/search$/,
  /^page-layouts\/(lead|deal|customer|object-[a-z][a-z0-9_]{0,39})$/,
];

/** A custom object's records as CSV or Excel, passed through as a file. */
export const customObjectDownloads: RegExp[] = [
  /^custom-objects\/[a-z][a-z0-9_]{0,39}\/records\/export$/,
];
