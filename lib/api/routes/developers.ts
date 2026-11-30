/**
 * Business → Developers: the company's API keys and outbound webhooks (backend/janus_api/developers).
 * The public API itself (/public/v1) is called on the API's own address with a key, never through
 * this signed-in bridge.
 */
export const developersRoutes: RegExp[] = [
  /^developers\/(overview|keys(\/\d+\/revoke)?|webhooks(\/\d+(\/(rotate-secret|test|deliveries(\/\d+\/retry)?))?)?)$/,
];
