import type { NextRequest } from "next/server";
import { sessionCookieNames } from "@/lib/auth/session-cookies";
import { signInFor } from "@/lib/auth/sign-in-path";
import { CLIENT_IP_HEADER, clientIp } from "@/lib/api/client-ip";

/**
 * The quote's PDF for a signed-in person, passed through as bytes (the JSON bridge at
 * /api/backend cannot carry a file). The API checks who may see it.
 */
export async function GET(request: NextRequest, ctx: RouteContext<"/print/quotes/[id]/pdf">) {
  const { id } = await ctx.params;
  if (!/^\d{1,18}$/.test(id)) return new Response("Not found", { status: 404 });
  const access = request.cookies.get(sessionCookieNames(request.url).accessCookie)?.value;
  if (!access) return Response.redirect(new URL(signInFor(request.nextUrl.pathname + request.nextUrl.search), request.url), 303);
  const version = request.nextUrl.searchParams.get("version");
  const query = version && /^\d{1,4}$/.test(version) ? `?version=${version}` : "";
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  const ip = clientIp((name) => request.headers.get(name));
  const upstream = await fetch(`${origin}/v1/quotes/${id}/pdf${query}`, {
    headers: { Authorization: `Bearer ${access}`, ...(ip ? { [CLIENT_IP_HEADER]: ip } : {}) },
    cache: "no-store",
    signal: AbortSignal.timeout(30000),
  }).catch(() => null);
  if (!upstream) return new Response("Janus could not reach the server. Try again.", { status: 503 });
  if (!upstream.ok) {
    const body = await upstream.json().catch(() => null);
    return new Response(body?.error?.message || "The PDF could not be made.", { status: upstream.status, headers: { "Content-Type": "text/plain; charset=utf-8" } });
  }
  return new Response(upstream.body, {
    headers: {
      "Content-Type": "application/pdf",
      "Content-Disposition": upstream.headers.get("content-disposition") || "attachment",
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
