import { NO_STORE, TOKEN, upstream } from "../../upstream";

function notFound(text: string, status = 404) {
  return new Response(text, { status, headers: { ...NO_STORE, "Content-Type": "text/plain; charset=utf-8" } });
}

/**
 * A link in a customer's email: the API answers with the address stored for that link (never one
 * taken from this request), and only a plain http(s) address is followed.
 */
export async function GET(request: Request, ctx: RouteContext<"/e/c/[token]">) {
  const { token } = await ctx.params;
  if (!TOKEN.test(token)) return notFound("This link is not valid.");
  const response = await upstream(request, "c", token).catch(() => null);
  if (!response) return notFound("We could not open this link just now. Try again in a moment.", 503);
  const location = response.headers.get("location") || "";
  if (response.status !== 302 || !/^https?:\/\/\S+$/i.test(location)) return notFound("This link is not valid.");
  return new Response(null, { status: 302, headers: { ...NO_STORE, Location: location } });
}
