/**
 * API paths for Business Management → Plugins (connected accounts) and each workspace's switches
 * (routes), on top of the main allowlist in app/api/backend/[...path]/route.ts.
 */
export const pluginsRoutes: RegExp[] = [
  /^plugins\/(catalog|connections|routes)$/,
  /^plugins\/connections\/\d+(\/(disconnect|reconnect|rotate-secret|test|events))?$/,
  /^plugins\/connections\/\d+\/events\/\d+\/retry$/,
  /^plugins\/routes\/\d+$/,
  // Marketplaces (IndiaMART, JustDial, TradeIndia, portal emails): connect, details, key, fetch.
  /^plugins\/marketplaces\/connections$/,
  /^plugins\/marketplaces\/\d+(\/(credentials|fetch))?$/,
  // Google Sheets / Google Forms and Typeform: sign in, pick, map (plugins/providers/router.py).
  /^plugins\/(google|typeform)\/(start|finish)$/,
  /^plugins\/google\/connections\/\d+(\/(picker|pick|preview|setup|poll|another))?$/,
  /^plugins\/typeform\/connections\/\d+(\/forms(\/[A-Za-z0-9]{1,32})?)?$/,
  // A Janus web form's embed HTML.
  /^web-forms\/\d+\/embed$/,
];
