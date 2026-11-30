const KEY = /^[a-f0-9]{16}$/;

/** A company's SAML service-provider metadata, for its IdP to import (also its entity ID). */
export async function GET(_request: Request, ctx: RouteContext<"/api/sso/saml/[key]/metadata">) {
  const { key } = await ctx.params;
  const notFound = () => new Response("Not found.", { status: 404, headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" } });
  if (!KEY.test(key)) return notFound();
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  const upstream = await fetch(new URL(`/v1/auth/sso/saml/${key}/metadata`, origin), { cache: "no-store", redirect: "error", signal: AbortSignal.timeout(15000) }).catch(() => null);
  if (!upstream?.ok) return notFound();
  return new Response(await upstream.text(), { headers: { "Content-Type": "application/samlmetadata+xml; charset=utf-8", "Cache-Control": "no-store" } });
}
