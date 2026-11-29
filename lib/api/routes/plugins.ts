/**
 * API paths for Business Management → Plugins (connected accounts) and each workspace's switches
 * (routes), on top of the main allowlist in app/api/backend/[...path]/route.ts.
 */
export const pluginsRoutes: RegExp[] = [
  /^plugins\/(catalog|connections|routes)$/,
  /^plugins\/connections\/\d+(\/(disconnect|reconnect|rotate-secret|test|events))?$/,
  /^plugins\/connections\/\d+\/events\/\d+\/retry$/,
  /^plugins\/routes\/\d+$/,
  // Meta: Facebook Login for Business, Lead Ads Pages and forms, backfill.
  /^plugins\/meta\/(status|login|finish)$/,
  /^plugins\/meta\/connections\/\d+\/(pages|backfill)$/,
];
