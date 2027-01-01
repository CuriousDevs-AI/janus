"use client";

export class APIError extends Error {
  status: number;
  code: string;
  /** What the screen needs to act on the error, e.g. the existing record to open instead. */
  detail?: Record<string, string>;
  constructor(message: string, status: number, code: string, detail?: Record<string, string>) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

const OFFLINE = "You're offline. Nothing was saved — try again when you're connected.";
const DOWN = "Janus can't be reached right now. Nothing was saved — try again in a minute.";
/** Offline is this device's trouble, Janus not answering is ours: say which. */
const unreachable = () => (typeof navigator !== "undefined" && navigator.onLine === false ? OFFLINE : DOWN);
/** What browsers say when a request never reached the server (Chrome, Firefox, Safari). */
const NETWORK_FAILURE = /^(Failed to fetch|NetworkError when attempting to fetch resource\.?|Load failed|Network request failed)$/;

/** fetch, with a request that could not reach Janus thrown as an APIError (status 0) in plain words. */
async function reach(input: string, init?: RequestInit) {
  try {
    return await fetch(input, init);
  } catch (error) {
    // fetch throws a TypeError only when the request never got an answer; a cancel stays as it is.
    if (error instanceof TypeError) throw new APIError(unreachable(), 0, "network");
    throw error;
  }
}

let refreshing: Promise<void> | undefined;
let refreshFailure: { at: number; error: unknown } | undefined;
const REFRESH_RETRY_MS = 30_000;
async function refreshSession() {
  // After a failed refresh, fail fast instead of re-running /me + /auth/refresh
  // for every queued request, so screens can show their offline state at once.
  if (refreshFailure && Date.now() - refreshFailure.at < REFRESH_RETRY_MS)
    throw refreshFailure.error;
  if (!refreshing) {
    const refresh = async () => {
      const check = await reach("/api/backend/me", { cache: "no-store" });
      if (check.ok) return; // Another tab may already have rotated the cookie.
      if (check.status !== 401) throw await responseError(check);
      const response = await reach("/api/backend/auth/refresh", {
        method: "POST",
      });
      if (!response.ok) throw await responseError(response);
    };
    const run = async () => {
      if (navigator.locks)
        await navigator.locks.request("janus-session", refresh);
      else await refresh();
    };
    refreshing = run()
      .then(() => {
        refreshFailure = undefined;
      })
      .catch((error) => {
        refreshFailure = { at: Date.now(), error };
        throw error;
      })
      .finally(() => {
        refreshing = undefined;
      });
  }
  return refreshing;
}

/** Fired when a request (other than /me, which the session reads itself) was refused because this
 * person's access to the company has ended. */
export const accessEnded = "janus-access-ended";

/** Fired when a request was refused because its workspace has been switched off. */
export const workspaceOff = "janus-workspace-off";

async function responseError(response: Response) {
  const data = await response.json().catch(() => null);
  if (response.status === 403 && data?.error?.code === "membership_inactive" && !response.url.endsWith("/me") && typeof window !== "undefined") window.dispatchEvent(new Event(accessEnded));
  if (response.status === 403 && data?.error?.code === "workspace_inactive" && typeof window !== "undefined") window.dispatchEvent(new Event(workspaceOff));
  return new APIError(
    data?.error?.message || "Request failed. Please try again.",
    response.status,
    data?.error?.code || "request_failed",
    data?.error?.detail && typeof data.error.detail === "object" ? data.error.detail : undefined,
  );
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await send(path, init);
  return response.status === 204 ? (undefined as T) : response.json();
}

/**
 * A page of a list, how many rows match in all (the X-Total-Count header) and how many come before
 * this page (X-Before-Count), each null when the server did not say.
 */
export async function apiPage<T>(path: string, init: RequestInit = {}): Promise<{ rows: T[]; total: number | null; before: number | null }> {
  const response = await send(path, init);
  const count = (name: string) => {
    const header = response.headers.get(name);
    return header !== null && /^\d+$/.test(header) ? Number(header) : null;
  };
  return { rows: (await response.json()) as T[], total: count("X-Total-Count"), before: count("X-Before-Count") };
}

async function send(path: string, init: RequestInit): Promise<Response> {
  const response = await apiFetch(path, init);
  if (!response.ok) throw await responseError(response);
  return response;
}

/**
 * The answer as it came, for a file or an image, or when the caller reads the status itself: an
 * expired session is refreshed and the request asked again, as for `api`.
 */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  // A form upload sets its own multipart type, with the boundary the browser picks.
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type"))
    headers.set("Content-Type", "application/json");
  const once = () =>
    reach(`/api/backend${path}`, {
      ...init,
      headers,
      cache: "no-store",
      credentials: "same-origin",
    });
  let response = await once();
  if (
    response.status === 401 &&
    (!path.startsWith("/auth/") || path.startsWith("/auth/logout")) &&
    !path.startsWith("/invitations/")
  ) {
    await refreshSession();
    response = await once();
  }
  return response;
}

export function message(error: unknown) {
  if (error instanceof TypeError && NETWORK_FAILURE.test(error.message)) return unreachable();
  return error instanceof Error
    ? error.message
    : "Something went wrong. Please try again.";
}
