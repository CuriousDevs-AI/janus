/**
 * The names of the sign-in cookies. A browser shares cookies across every port of one host, so
 * two local copies of Janus (the app on :3011 and a branch's copy on :3021, say) would overwrite
 * each other's sign-in. Outside production each port keeps its own cookies; in production the
 * names stay as they are. Every server route that reads the sign-in uses this.
 */
export function sessionCookieNames(requestUrl: string) {
  const port = process.env.NODE_ENV === "production" ? "" : new URL(requestUrl).port;
  const suffix = port ? `_${port}` : "";
  return { accessCookie: `janus_access${suffix}`, refreshCookie: `janus_refresh${suffix}` };
}
