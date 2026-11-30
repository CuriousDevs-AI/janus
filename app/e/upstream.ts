import { CLIENT_IP_HEADER, clientIp } from "@/lib/api/client-ip";

/**
 * The open image and link redirect in customers' emails (backend crm/email_tracking_router.py).
 * No sign-in: the signed token is the key. The browser string goes along as it came (an empty one
 * is itself a sign of a machine), and the address only for the API's per-network limit.
 */
export const TOKEN = /^[oc]\d{1,18}x\d{1,18}x\d{1,2}\.[A-Za-z0-9_-]{22}$/;

export function upstream(request: Request, kind: "o" | "c", token: string) {
  const out = new Headers({ "User-Agent": (request.headers.get("user-agent") || "").slice(0, 512) });
  const ip = clientIp((name) => request.headers.get(name));
  if (ip) out.set(CLIENT_IP_HEADER, ip);
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  return fetch(`${origin}/v1/public/email/${kind}/${token}`, {
    headers: out,
    cache: "no-store",
    redirect: "manual",
    signal: AbortSignal.timeout(kind === "o" ? 3000 : 8000),
  });
}

export const NO_STORE = {
  "Cache-Control": "no-store, no-cache, must-revalidate, private",
  "X-Robots-Tag": "noindex",
  "Referrer-Policy": "no-referrer",
};
