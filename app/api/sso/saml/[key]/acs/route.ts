import type { NextRequest } from "next/server";
import { CLIENT_IP_HEADER, clientIp } from "@/lib/api/client-ip";

const KEY = /^[a-f0-9]{16}$/;
const STATE = /^[A-Za-z0-9_-]{32,128}$/;

/**
 * A company's SAML Assertion Consumer Service: the IdP's sign-in page posts the signed response
 * here (from the IdP's own site, so no same-origin check is possible; the signature, the request
 * it answers and the browser key checked on /sso/callback are what protect it). The API checks
 * it; the browser then goes on to /sso/callback, which finishes signing in from this site.
 */
export async function POST(request: NextRequest, ctx: RouteContext<"/api/sso/saml/[key]/acs">) {
  const { key } = await ctx.params;
  const appOrigin = process.env.JANUS_APP_ORIGIN || request.nextUrl.origin;
  const back = (query: Record<string, string>) =>
    new Response(null, { status: 303, headers: { Location: `${appOrigin}/sso/callback?${new URLSearchParams(query)}`, "Cache-Control": "no-store" } });
  if (!KEY.test(key)) return back({ error: "This sign-in address is not valid. Ask your Janus admin to check the ACS URL in your IdP." });
  const form = await request.formData().catch(() => null);
  const samlResponse = form?.get("SAMLResponse");
  const relayState = form?.get("RelayState");
  if (typeof samlResponse !== "string" || !samlResponse || samlResponse.length > 700_000) return back({ error: "The identity provider sent no sign-in response." });
  if (typeof relayState !== "string" || !STATE.test(relayState)) {
    return back({ error: "Start signing in from the Janus sign-in page (Continue with SSO). Signing in from the identity provider's app list is not supported yet." });
  }
  const headers = new Headers({ "Content-Type": "application/x-www-form-urlencoded", "User-Agent": (request.headers.get("user-agent") || "Janus web").slice(0, 512) });
  const ip = clientIp((name) => request.headers.get(name));
  if (ip) headers.set(CLIENT_IP_HEADER, ip);
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  const upstream = await fetch(new URL(`/v1/auth/sso/saml/${key}/acs`, origin), {
    method: "POST",
    headers,
    body: new URLSearchParams({ SAMLResponse: samlResponse, RelayState: relayState }),
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(30000),
  }).catch(() => null);
  if (!upstream) return back({ error: "Janus could not reach its server. Try again." });
  const data = await upstream.json().catch(() => null);
  if (!upstream.ok || typeof data?.state !== "string") return back({ error: data?.error?.message || "Your identity provider's answer could not be checked. Start again." });
  return back({ state: data.state, saml: "1" });
}
