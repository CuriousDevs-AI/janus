import { TOKEN, upstream } from "../../upstream";

export async function GET(_request: Request, ctx: RouteContext<"/q/[token]/signed-pdf">) {
  const { token } = await ctx.params;
  if (!TOKEN.test(token)) return new Response("This link is not valid.", { status: 404 });
  const response = await upstream(`${token}/signed-pdf`).catch(() => null);
  if (!response) return new Response("We could not reach the server. Try again.", { status: 503 });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    return new Response(body?.error?.message || "The signed copy is not available.", { status: response.status, headers: { "Content-Type": "text/plain; charset=utf-8" } });
  }
  return new Response(response.body, {
    headers: {
      "Content-Type": "application/pdf",
      "Content-Disposition": response.headers.get("content-disposition") || "attachment",
      "Cache-Control": "private, no-store",
      "X-Content-Type-Options": "nosniff",
      "X-Robots-Tag": "noindex",
    },
  });
}
