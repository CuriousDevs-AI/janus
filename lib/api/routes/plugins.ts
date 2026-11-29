/**
 * API paths for Business Management → Plugins (connected accounts) and each workspace's switches
 * (routes), on top of the main allowlist in app/api/backend/[...path]/route.ts.
 */
export const pluginsRoutes: RegExp[] = [
  /^plugins\/(catalog|connections|routes)$/,
  /^plugins\/connections\/\d+(\/(disconnect|reconnect|rotate-secret|test|events|mail|calls))?$/,
  /^plugins\/connections\/\d+\/events\/\d+\/retry$/,
  /^plugins\/routes\/\d+$/,
  // Email inboxes: the ways this server offers, IMAP, and Microsoft 365 / Gmail sign-in.
  /^plugins\/email\/(ways|imap)$/,
  /^plugins\/email\/oauth\/(microsoft|gmail)\/(start|finish)$/,
];
