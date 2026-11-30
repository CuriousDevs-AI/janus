/**
 * The booking page loads its first view from the web server, outside the signed-in bridge; later
 * calls (open times, booking, reschedule, cancel) go through /api/backend/public/booking/....
 */
export const SLUG = /^[a-z0-9][a-z0-9-]{3,39}$/;
export const MANAGE_TOKEN = /^[A-Za-z0-9_-]{30,80}$/;

export async function upstream(path: string) {
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  return fetch(`${origin}/v1/public/booking/${path}`, { cache: "no-store", signal: AbortSignal.timeout(20000) });
}
