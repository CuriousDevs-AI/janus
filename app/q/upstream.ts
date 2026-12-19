import { cookies, headers } from "next/headers";
import { CLIENT_IP_HEADER, clientIp } from "@/lib/api/client-ip";
import { sessionCookieNames } from "@/lib/auth/session-cookies";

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
  const ip = clientIp((name) => incoming.get(name));
  if (ip) out.set(CLIENT_IP_HEADER, ip);
  // Someone signed in to Janus (a salesperson checking their own link) goes as themselves, so the
  // API does not count them as the customer opening it.
  const { accessCookie } = sessionCookieNames(`http://${incoming.get("host") ?? "localhost"}`);
  const access = (await cookies()).get(accessCookie)?.value;
  if (access) out.set("Authorization", `Bearer ${access}`);
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  return fetch(`${origin}/v1/public/quotes/${path}`, { ...init, headers: out, cache: "no-store", signal: AbortSignal.timeout(30000) });
}
