/**
 * The browser's address, passed to the API as X-Janus-Client-IP so a company's approved networks
 * (Sign-in & security) and the sign-in records see the real network, not this web server.
 *
 * Off unless JANUS_CLIENT_IP_FROM names the header the load balancer in front of this app sets:
 * "x-forwarded-for" (its last entry, the one the nearest proxy added) or a single-address header
 * such as "cf-connecting-ip" or "x-real-ip". Only set it when every request reaches this app
 * through that proxy: a header a browser sends straight to this app can say anything. The API
 * believes the header only from addresses in its JANUS_TRUSTED_PROXIES.
 */
export const CLIENT_IP_HEADER = "X-Janus-Client-IP";

export function clientIp(read: (name: string) => string | null): string | null {
  const from = (process.env.JANUS_CLIENT_IP_FROM || "").trim().toLowerCase();
  if (!/^[a-z0-9-]{1,64}$/.test(from)) return null;
  const raw = read(from);
  if (!raw) return null;
  const value = (from === "x-forwarded-for" ? raw.split(",").at(-1) : raw)?.trim() ?? "";
  return /^[0-9A-Fa-f:.]{2,45}$/.test(value) ? value : null;
}
