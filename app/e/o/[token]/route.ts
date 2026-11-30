import { NO_STORE, TOKEN, upstream } from "../../upstream";

// A 1x1 transparent GIF: the answer whatever happens, so an email never shows a broken image.
const GIF = Uint8Array.from(atob("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"), (c) => c.charCodeAt(0));

export async function GET(request: Request, ctx: RouteContext<"/e/o/[token]">) {
  const { token } = await ctx.params;
  // The API answers at once and records the open afterwards; a failure here only loses the count.
  if (TOKEN.test(token)) await upstream(request, "o", token).catch(() => null);
  return new Response(GIF, { headers: { ...NO_STORE, "Content-Type": "image/gif", "Content-Length": String(GIF.byteLength) } });
}
