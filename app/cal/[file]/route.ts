import type { NextRequest } from "next/server";

/**
 * A person's Janus calendar feed (iCalendar), read by Google Calendar, Outlook or Apple Calendar
 * from a secret link made in My account → Calendar. No sign-in: the token is the key, and the API
 * refuses one it did not sign or that was turned off.
 */
const FILE = /^[a-f0-9]{32}-[a-f0-9]{16}\.ics$/;

export async function GET(_request: NextRequest, ctx: RouteContext<"/cal/[file]">) {
  const { file } = await ctx.params;
  const missing = () => new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
  if (!FILE.test(file)) return missing();
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  const upstream = await fetch(`${origin}/v1/public/calendar-feed/${file.slice(0, -4)}`, { cache: "no-store", signal: AbortSignal.timeout(30000) }).catch(() => null);
  if (!upstream) return new Response("Janus could not be reached. Try again later.", { status: 503 });
  if (!upstream.ok) return missing();
  return new Response(await upstream.text(), {
    headers: {
      "Content-Type": "text/calendar; charset=utf-8",
      "Content-Disposition": 'inline; filename="janus.ics"',
      "Cache-Control": "private, max-age=300",
      "X-Robots-Tag": "noindex",
    },
  });
}
