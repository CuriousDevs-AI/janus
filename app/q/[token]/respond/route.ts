import type { NextRequest } from "next/server";
import { TOKEN, upstream } from "../../upstream";

/** Accept or decline, from the customer's page. Only this site's own page may post here. */
export async function POST(request: NextRequest, ctx: RouteContext<"/q/[token]/respond">) {
  const { token } = await ctx.params;
  const fail = (message: string, status: number) => Response.json({ error: { message } }, { status, headers: { "Cache-Control": "no-store" } });
  if (!TOKEN.test(token)) return fail("This link is not valid.", 404);
  const origin = request.headers.get("origin");
  if (origin !== (process.env.JANUS_APP_ORIGIN || request.nextUrl.origin)) return fail("Reload the page and try again.", 403);
  const body = await request.json().catch(() => null);
  const action = body?.action;
  if (action !== "accept" && action !== "decline") return fail("Choose accept or decline.", 422);
  const payload = action === "accept"
    ? { name: String(body.name ?? ""), contact: String(body.contact ?? ""), agree: body.agree === true, version: Number(body.version) }
    : { reason: String(body.reason ?? ""), version: Number(body.version) };
  const response = await upstream(`${token}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).catch(() => null);
  if (!response) return fail("We could not reach the server. Try again.", 503);
  const data = await response.json().catch(() => null);
  if (!response.ok && data?.error?.code === "validation_error") return fail("Check what you typed and try again.", 422);
  return Response.json(data, { status: response.status, headers: { "Cache-Control": "no-store" } });
}
