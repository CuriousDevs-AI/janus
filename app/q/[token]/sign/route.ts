import type { NextRequest } from "next/server";
import { TOKEN, upstream } from "../../upstream";

/**
 * The customer's electronic signature, from their quotation page: "start" emails a six-digit code,
 * "sign" sends the code with the typed name and drawn signature. Only this site's own page may post.
 */
export async function POST(request: NextRequest, ctx: RouteContext<"/q/[token]/sign">) {
  const { token } = await ctx.params;
  const fail = (message: string, status: number) => Response.json({ error: { message } }, { status, headers: { "Cache-Control": "no-store" } });
  if (!TOKEN.test(token)) return fail("This link is not valid.", 404);
  const origin = request.headers.get("origin");
  if (origin !== (process.env.JANUS_APP_ORIGIN || request.nextUrl.origin)) return fail("Reload the page and try again.", 403);
  const body = await request.json().catch(() => null);
  const step = body?.step;
  if (step !== "start" && step !== "sign") return fail("Reload the page and try again.", 422);
  const who = { name: String(body.name ?? ""), email: String(body.email ?? ""), version: Number(body.version) };
  const payload = step === "start"
    ? who
    : { ...who, code: String(body.code ?? ""), signature: String(body.signature ?? ""), agree: body.agree === true };
  const response = await upstream(step === "start" ? `${token}/sign/start` : `${token}/sign`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).catch(() => null);
  if (!response) return fail("We could not reach the server. Try again.", 503);
  const data = await response.json().catch(() => null);
  if (!response.ok && data?.error?.code === "validation_error") return fail("Check your name, email and code, then try again.", 422);
  return Response.json(data, { status: response.status, headers: { "Cache-Control": "no-store" } });
}
