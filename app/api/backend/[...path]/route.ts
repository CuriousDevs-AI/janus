import { NextRequest, NextResponse } from "next/server";
import { analyticsRoutes } from "@/lib/api/routes/analytics";
import { auditRoutes } from "@/lib/api/routes/audit";
import { businessRoutes } from "@/lib/api/routes/business";
import { companyRoutes } from "@/lib/api/routes/company";
import { peopleRoutes } from "@/lib/api/routes/people";
import { securityRoutes } from "@/lib/api/routes/security";
import { automationsRoutes } from "@/lib/api/routes/automations";
import { importsRoutes } from "@/lib/api/routes/imports";
import { knowledgeRoutes } from "@/lib/api/routes/knowledge";
import { pluginsRoutes } from "@/lib/api/routes/plugins";
import { quotesRoutes } from "@/lib/api/routes/quotes";
import { sequencesRoutes } from "@/lib/api/routes/sequences";
import { crmRoutes, crmDownloads } from "@/lib/api/routes/crm";
import { teamRoutes } from "@/lib/api/routes/team";
import { emailTrackingRoutes } from "@/lib/api/routes/email-tracking";
import { scoringRoutes } from "@/lib/api/routes/scoring";
import { calendarRoutes, publicBookingRoute } from "@/lib/api/routes/calendar";
import { developersRoutes } from "@/lib/api/routes/developers";
import { customObjectRoutes, customObjectDownloads } from "@/lib/api/routes/custom-objects";
import { privacyRoutes, publicPrivacyRoute } from "@/lib/api/routes/privacy";
import { callAudioRoute, callIntelRoutes } from "@/lib/api/routes/calls";
import { sessionCookieNames } from "@/lib/auth/session-cookies";
import { CLIENT_IP_HEADER, clientIp } from "@/lib/api/client-ip";

// Paths added per area (lib/api/routes/*.ts), each owned by one area.
const AREA_ROUTES: RegExp[] = [...sequencesRoutes, ...quotesRoutes, ...automationsRoutes, ...knowledgeRoutes, ...analyticsRoutes,
  ...pluginsRoutes, ...importsRoutes, ...businessRoutes, ...securityRoutes, ...auditRoutes, ...peopleRoutes, ...companyRoutes,
  ...crmRoutes, ...teamRoutes, ...emailTrackingRoutes, ...scoringRoutes, ...calendarRoutes, ...developersRoutes, ...customObjectRoutes, ...privacyRoutes, ...callIntelRoutes];

const cookieOptions = { httpOnly: true, secure: process.env.NODE_ENV === "production", sameSite: "lax" as const, path: "/" };
const publicAuth = new Set(["auth/signup", "auth/login", "auth/forgot-password", "auth/reset-password", "auth/verify-email", "auth/resend-verification", "auth/two-step", "auth/sso/start", "auth/sso/finish"]);

function error(code: string, message: string, status: number) {
  return NextResponse.json({ error: { code, message } }, { status, headers: { "Cache-Control": "no-store" } });
}

async function bridge(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const { path } = await context.params;
  // Store keys look like janus.finance.v1, so a segment may also carry dots when it starts with "janus.".
  // HR record keys may carry dots and colons too (config/org.departments), as the last segment of hr/records.
  const hrKey = (segment: string, index: number) => index === 3 && path[0] === "hr" && path[1] === "records" && /^[A-Za-z0-9][A-Za-z0-9_.:-]*$/.test(segment);
  if (path.some((segment, index) => !/^[A-Za-z0-9_-]+$/.test(segment) && !/^janus\.[a-z0-9.-]+$/.test(segment) && !hrKey(segment, index))) return error("not_found", "Endpoint not found.", 404);
  const route = path.join("/");
  const allowed = /^(audit\/events|ai\/(status|setup\/[a-z_]+|usage(\/summary)?|quality|feedback|credentials(\/[a-z_]+(\/test)?)?|chats\/[a-z][a-z-]{1,39})|auth\/(signup|login|refresh|logout|logout-all|forgot-password|reset-password|verify-email|resend-verification|sessions(\/\d+)?)|me(\/(switch-tenant|change-password))?|billing(\/(plan|details|preview|sample-invoices|checkout(\/verify)?))?|members(\/(directory|\d+(\/workspace-access)?))?|roles|teams(\/\d+(\/members(\/\d+)?)?)?|portfolio\/(ai-models\/[a-z_]+|ai-keys\/[a-z_]+(\/(test|companies|revoke))?|summary|activity|trends|knowledge|preferences|alerts|customers|intercompany(\/bills)?|compliance\/register|intelligence\/(models|ask|history|report)|companies(\/\d+\/(targets|compliance|registration|details|logo|filings\/[a-z0-9]+_[0-9a-z-]+|ai\/(openai|anthropic|gemini|openai_compatible|openrouter|groq|cerebras|mistral|sambanova|github|nvidia|huggingface)(\/(test|move))?|knowledge\/\d+(\/approve)?|documents(\/\d+(\/file)?)?|payroll(\/\d{4}-\d{2})?|bank-statement|invoices|bills|history(\/customers)?|customers\/merges(\/\d+)?|opening-balances(\/(customer|supplier)-\d+)?))?|access(\/remove)?|digest(\/preview)?)|business\/(setup|settings(\/[a-z_]+)?|automation-analytics|agents\/(health-brief|monthly-review|sales-agent)\/preview|advisor|reports\/(summary|figures|pins|saved(\/\d+)?|schedules(\/\d+(\/send)?)?)|automation-catalog|automation-templates|automation-folders(\/\d+)?|runs\/\d+(\/(retry|cancel))?|automations(\/executions(\/\d+\/approve)?|\/\d+(\/(run|draft|publish|test|on|off|archive|runs|enrollment-preview|folder)(\/\d+)?)?)?)|organization\/profile|workspaces(\/\d+\/deactivate)?|sources(\/presets|\/metrics|\/\d+(\/(events(\/\d+\/retry)?|test|embed|rotate-secret|keys(\/\d+)?))?)?|leads(\/(assign|filter-options|bulk-delete|bulk-stage|score-all|summary)|\/\d+(\/(deal|notes|events|detail|score|claim|tags(\/\d+)?))?)?|contacts\/\d+(\/(calls(\/browser)?|account|company|notes|detail|consent|journey|archive|restore|entries(\/\d+)?|tags(\/\d+)?))?|customers(\/summary)?|accounts(\/\d+)?|deals(\/\d+(\/(events|items(\/\d+)?|quote|quote-setup|owner|splits|billing))?)?|crm\/people|activities(\/(summary|analysis|team|bulk|morning-summary)|\/(\d+(\/(complete|reschedule|reopen|history))?))?|tags(\/\d+)?|forecast(\/reps)?|duplicates\/([a-z]+|\d+\/(merge|dismiss))|sequences(\/\d+(\/(enroll|enrollments(\/\d+)?|stats))?)?|quotes(\/\d+(\/(revise|versions|document))?)?|custom-fields(\/[\w]+)?|custom-field-values\/(lead|contact|deal)\/\d+(\/\d+)?|templates(\/(summary|variables|languages|validate)|\/\d+(\/(duplicate|archive|restore|versions))?)?|web-forms(\/\d+)?|products(\/\d+)?|crm-workspaces(\/\d+(\/(archive|members(\/\d+)?))?)?|targets|attachments(\/(customer|lead|deal|contact)\/\d+|\/\d+(\/file)?)|calls\/\d+(\/(end|signal|stream|recording))?|push\/(key|subscriptions(\/remove)?)|hr\/payroll\/\d{4}-\d{2}(\/[a-z]{4,8})?|hr\/(payslips|my-assets)|hr\/statutory\/(\d{4}-\d{2}|filings(\/[a-z]{2,4}_\d{4}-\d{2})?)|hr\/settlement\/[A-Za-z0-9_-]{1,80}|hr\/files\/([0-9a-f]{32}|[a-z_]{6,16}\/[A-Za-z0-9_-]{1,80})|hr\/asset-requests(\/[A-Za-z0-9_-]{1,80})?|hr\/records(\/seed|\/[a-z_]{2,24}\/[A-Za-z0-9_.:%-]{1,120})?|public\/calls\/[A-Za-z0-9_-]{20,100}(\/(join|signal|leave|stream|recording))?|whatsapp\/(connection|numbers(\/(provider|email|\d+(\/health)?))?|embedded-signup|templates|tags|views|agents|agent-status|routing|events|stream|usage|quick-replies(\/\d+)?|conversations(\/start|\/\d+(\/(messages(\/\d+\/(react|retry))?|media|typing|ai\/summary|assign|status|priority|read|notes|variables|members(\/\d+)?|tags(\/\d+)?))?)?|media\/\d+|contacts\/\d+\/conversation)|invitations(\/[A-Za-z0-9_-]+(\/(accept|resend))?)?|workspace-state\/janus\.[a-z0-9.-]+|vendor-bank-accounts(\/\d+\/(approve|reject))?|project-timelines(\/[A-Za-z0-9_-]+(\/(entries|members(\/\d+)?|archive|stream))?)?|project-records(\/[A-Za-z0-9_-]+(\/(milestones(\/[A-Za-z0-9_-]+\/status)?|tasks(\/[A-Za-z0-9_-]+\/status)?|hours|allocations|close|customer-state|changes(\/\d+\/decision)?))?)?|finance\/(books|deals|expenses|petty-cash|bank-movements|bank-lines\/import|bank-lines\/\d+\/match|settings|close-reviews|budget-plans)|finance\/budget-lines(\/[A-Za-z0-9_-]+\/(draws|releases|allocations))?|finance\/invoices(\/\d+\/(payments|credit-notes)|\/from-quote\/\d+)?|finance\/credit-notes\/\d+\/(approve|reject)|operations\/(ledger|import|items(\/[A-Za-z0-9_.-]+\/(receipts|adjustments))?|adjustments\/\d+\/(approve|reject)|dispatches(\/\d+(\/(checkpoints\/(picked|packed|shipped)|deliver))?)?|returns(\/\d+\/inspect)?|transfers(\/\d+\/receive)?|counts|purchase-orders(\/[A-Za-z0-9_.-]+\/receive)?|requisitions(\/[A-Za-z0-9_.-]+\/(approve|reject|order))?)|finance\/goods|finance\/bills(\/\d+\/(payments|blocked-credit|debit-notes))?|finance\/debit-notes\/\d+\/(approve|reject)|finance\/fund-requests(\/[A-Za-z0-9_.-]+\/(owner-approve|finance-approve|reject))?|company-rules|it\/changes(\/\d+\/(decision|complete))?|it\/software-requests(\/\d+\/(decision|provision))?|it\/policies(\/\d+\/acknowledge)?|channels\/(templates(\/\d+\/(submit|edit-on-provider|provider|parameters|status-history|analytics))?|templates\/sync|variables|suppression(\/[^/]+)?)|unsubscribe\/[A-Za-z0-9:_-]+|support\/people|support\/tickets(\/summary|\/[A-Za-z0-9_.-]+\/(status|assign|resolve|history|notes|replies))?|team\/(people|search|ice-servers|attachments\/\d+|voice\/\d+(\/(join|leave|state|signal|signals|stream))?|channels(\/\d+\/(join|leave))?|conversations|spaces\/\d+\/(messages|read|files|posts)|messages\/\d+(\/(replies|respond|reactions(\/remove)?))?|announcements)?)$/;
  if (!allowed.test(route) && !AREA_ROUTES.some((pattern) => pattern.test(route)) && !callAudioRoute(route)) return error("not_found", "Endpoint not found.", 404);
  const mutating = !["GET", "HEAD"].includes(request.method);
  if (mutating && request.headers.get("origin") !== (process.env.JANUS_APP_ORIGIN || new URL(request.url).origin)) {
    return error("invalid_origin", "Reload Janus and try again.", 403);
  }
  const { accessCookie, refreshCookie } = sessionCookieNames(request.url);
  const access = request.cookies.get(accessCookie)?.value;
  // A customer on a browser call link has no account: the link's token is the key.
  const publicRoute = publicAuth.has(route) || route.startsWith("invitations/") || route.startsWith("public/calls/") || publicBookingRoute(route) || publicPrivacyRoute(route) || callAudioRoute(route);
  if (!access && !publicRoute && route !== "auth/refresh") return error("unauthorized", "Sign in to continue.", 401);
  try {
    const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
    const target = new URL(`/v1/${route}${new URL(request.url).search}`, origin);
    const headers = new Headers({ "User-Agent": (request.headers.get("user-agent") || "Janus web").slice(0, 512) });
    if (access) headers.set("Authorization", `Bearer ${access}`);
    const ip = clientIp((name) => request.headers.get(name));
    if (ip) headers.set(CLIENT_IP_HEADER, ip);
    // A call recording is played in pieces (the player asks for byte ranges to seek).
    for (const name of ["content-type", "idempotency-key", "last-event-id", ...(callAudioRoute(route) ? ["range"] : [])]) {
      const value = request.headers.get(name);
      if (value) headers.set(name, value);
    }
    let body: ArrayBuffer | string | undefined;
    if (route === "auth/refresh") {
      const token = request.cookies.get(refreshCookie)?.value;
      if (!token) return error("unauthorized", "Sign in to continue.", 401);
      headers.set("Content-Type", "application/json");
      body = JSON.stringify({ refresh_token: token });
    } else if (mutating && request.body) {
      const reader = request.body.getReader();
      const chunks: Uint8Array[] = [];
      let size = 0;
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        size += value.byteLength;
        // A 5 MB file plus its multipart wrapping; the API holds the file itself to 5 MB.
        // Chat attachments may be up to 16 MB (WhatsApp's video and audio limit); a file for the
        // guided importer up to 50 MB (200,000 rows), as a browser call's recording.
        const cap = /^whatsapp\/conversations\/\d+\/media$/.test(route) ? 16 : route === "imports" || /^calls\/\d+\/recording$/.test(route) ? 50 : 5;
        if (size > cap * 1024 * 1024 + 64 * 1024) {
          await reader.cancel();
          return error("payload_too_large", `Upload no more than ${cap} MB.`, 413);
        }
        chunks.push(value);
      }
      const bytes = new Uint8Array(size);
      let offset = 0;
      for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
      body = bytes.buffer;
    }
    // A live stream stays open until the browser leaves; it is not buffered or subject to the request timeout.
    // The whole-business export is built by the worker; its ZIP (which can be large) downloads for as long as the browser keeps the download going.
    const streaming = route.endsWith("/stream") && request.method === "GET";
    const bigDownload = /^business\/exports\/\d+\/file$/.test(route) && request.method === "GET";
    const upstream = await fetch(target, { method: request.method, headers, body, cache: "no-store", redirect: "error", signal: streaming || bigDownload ? request.signal : AbortSignal.timeout(45000) });
    // A team file, a company document or logo, or the business export is passed through as bytes, with the type and disposition the API chose.
    // People upload these files, so they open sandboxed: nothing in one can run as the person viewing it.
    // Janus's own pages may show one in a frame (a PDF preview); other sites may not.
    if (upstream.ok && request.method === "GET" && /^(hr\/files\/[0-9a-f]{32}|team\/attachments\/\d+|attachments\/\d+\/file|portfolio\/companies\/\d+\/(logo|documents\/\d+\/file)|business\/exports\/\d+\/file|whatsapp\/media\/\d+|imports\/\d+\/errors)$/.test(route)) {
      return new Response(upstream.body, { status: upstream.status, headers: { "Content-Type": upstream.headers.get("content-type") || "application/octet-stream", "Content-Disposition": upstream.headers.get("content-disposition") || "attachment", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; frame-ancestors 'self'", "Cache-Control": "private, no-cache" } });
    }
    // A call recording: the bytes (or the part asked for) as the API sent them, for the audio player.
    if (upstream.ok && request.method === "GET" && callAudioRoute(route)) {
      const passed = new Headers({ "Content-Type": upstream.headers.get("content-type") || "audio/mpeg", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "Accept-Ranges": "bytes" });
      for (const name of ["content-range", "content-length"]) { const value = upstream.headers.get(name); if (value) passed.set(name, value); }
      return new Response(upstream.body, { status: upstream.status, headers: passed });
    }
    // A CRM list export (CSV or Excel) streams through as the file the API built, with its row count and, when the API stopped at its limit, that limit.
    if (upstream.ok && (request.method === "GET" || request.method === "POST") && [...crmDownloads, ...customObjectDownloads].some((pattern) => pattern.test(route))) {
      const passed = new Headers({ "Content-Type": upstream.headers.get("content-type") || "application/octet-stream", "Content-Disposition": upstream.headers.get("content-disposition") || "attachment", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache" });
      for (const name of ["X-Export-Rows", "X-Export-Truncated"]) { const value = upstream.headers.get(name); if (value && /^\d+$/.test(value)) passed.set(name, value); }
      return new Response(upstream.body, { headers: passed });
    }
    if (streaming && upstream.ok) {
      return new Response(upstream.body, { headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-store", "X-Accel-Buffering": "no" } });
    }
    const data = upstream.status === 204 ? undefined : await upstream.json();
    // The password (or the company's single sign-on) was right and the account uses two-step sign-in: the browser sends a code next.
    if (upstream.ok && (route === "auth/login" || route === "auth/sso/finish") && data?.two_step_required === true && typeof data?.challenge === "string") {
      return NextResponse.json({ two_step_required: true, challenge: data.challenge }, { headers: { "Cache-Control": "no-store" } });
    }
    const issuesTokens = route === "auth/login" || route === "auth/two-step" || route === "auth/sso/finish" || route === "auth/refresh" || route === "me/switch-tenant" || route.endsWith("/accept");
    if (upstream.ok && issuesTokens) {
      if (typeof data?.access_token !== "string" || typeof data?.refresh_token !== "string") return error("backend_error", "Invalid session response.", 502);
      const response = NextResponse.json({ message: "Signed in." }, { headers: { "Cache-Control": "no-store" } });
      response.cookies.set(accessCookie, data.access_token, { ...cookieOptions, maxAge: data.expires_in });
      response.cookies.set(refreshCookie, data.refresh_token, { ...cookieOptions, maxAge: 30 * 86400 });
      return response;
    }
    // Public ingestion URLs belong to the API origin, not this authenticated web bridge.
    if (upstream.ok && route.startsWith("sources")) {
      for (const row of Array.isArray(data) ? data : [data]) {
        for (const field of ["ingestUrl", "webhookUrl"]) {
          if (typeof row?.[field] === "string" && row[field].startsWith("/v1/ingest/")) {
            row[field] = new URL(row[field], process.env.JANUS_PUBLIC_API_URL || origin).toString();
          }
        }
      }
    }
    const response = data === undefined
      ? new NextResponse(null, { status: upstream.status })
      : NextResponse.json(data, { status: upstream.status });
    response.headers.set("Cache-Control", "no-store");
    // A paged list's true total, and how many come before this page, so the page can say "26–50 of 1,240".
    for (const name of ["X-Total-Count", "X-Before-Count"]) {
      const count = upstream.headers.get(name);
      if (count && /^\d+$/.test(count)) response.headers.set(name, count);
    }
    if ((upstream.ok && ["auth/logout", "auth/logout-all"].includes(route)) || (route === "auth/refresh" && [401, 403].includes(upstream.status))) {
      response.cookies.set(accessCookie, "", { ...cookieOptions, maxAge: 0 });
      response.cookies.set(refreshCookie, "", { ...cookieOptions, maxAge: 0 });
    }
    return response;
  } catch {
    return error("backend_unavailable", "Janus could not reach the API. Please try again.", 503);
  }
}

export { bridge as GET, bridge as POST, bridge as PUT, bridge as PATCH, bridge as DELETE };
