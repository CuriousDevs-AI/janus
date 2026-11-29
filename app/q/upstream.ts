import { headers } from "next/headers";

/**
 * The customer's link talks to the API from the web server, outside the signed-in bridge. The
 * customer's address and browser go along, so an acceptance records who it really came from.
 */
export const TOKEN = /^[A-Za-z0-9_-]{30,80}$/;

export async function upstream(path: string, init: RequestInit = {}) {
  const incoming = await headers();
  const forwarded = (incoming.get("x-forwarded-for") || incoming.get("x-real-ip") || "").split(",")[0].trim();
  const out = new Headers(init.headers);
  out.set("User-Agent", (incoming.get("user-agent") || "Unknown browser").slice(0, 512));
  if (forwarded) out.set("X-Forwarded-For", forwarded);
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  return fetch(`${origin}/v1/public/quotes/${path}`, { ...init, headers: out, cache: "no-store", signal: AbortSignal.timeout(30000) });
}
