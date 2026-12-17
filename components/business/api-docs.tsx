"use client";

import Link from "next/link";
import { AlertTriangle, ArrowLeft, ExternalLink } from "lucide-react";
import { PageHeader } from "@/components/shared/page-header";
import { SectionCard } from "@/components/settings/section-ui";
import { Button } from "@/components/ui/button";
import { useSession } from "@/components/auth/session-provider";
import { useApi } from "@/lib/api/use-api";
import { CopyButton, type DevelopersOverview } from "@/components/business/developer-settings";

const has = (permissions: string[], permission: string) => permissions.includes("*") || permissions.includes(permission);

function Code({ children }: { children: string }) {
  return <div className="relative">
    <pre className="overflow-x-auto border border-border bg-surface-2 p-3 pr-20 font-mono text-[12px] leading-relaxed">{children}</pre>
    <div className="absolute right-1.5 top-1.5"><CopyButton value={children} /></div>
  </div>;
}

/** How to call the public API from this company's own systems, with this server's address. */
export function ApiDocs() {
  const session = useSession();
  const allowed = has(session.permissions, "settings:manage");
  const live = useApi<DevelopersOverview>(allowed ? "/developers/overview" : null);
  const o = live.data;
  const base = o?.baseUrl ?? "https://api.example.in/public/v1";
  const auth = `-H "Authorization: Bearer $JANUS_API_KEY"`;

  return <div className="mx-auto flex max-w-[1100px] flex-col">
    <PageHeader
      title="API docs"
      description="Read and change your leads, deals, customers, tasks and quotes from your own software, and check the webhooks Janus sends you."
      actions={<Button size="sm" variant="ghost" asChild><Link href="/business/developers?workspace=business"><ArrowLeft />Keys and webhooks</Link></Button>}
    />
    <div className="flex flex-col gap-4 px-4 pb-10 sm:px-6">
      {!allowed ? <SectionCard><p className="text-sm text-muted-foreground">Only the Owner and admins can see the API docs and make keys.</p></SectionCard> : live.loading ? <SectionCard><p className="text-sm text-muted-foreground">Loading…</p></SectionCard> : live.error || !o ? <SectionCard><p className="text-sm text-danger">{live.error ?? "Could not load the API details."}</p></SectionCard> : <>
        <SectionCard title="Your API address" description="Every request goes here, with a key made under Business → Developers / API.">
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 break-all border border-border bg-surface-2 px-2 py-1.5 font-mono text-sm">{base}</code>
            <CopyButton value={base} />
            <Button size="sm" variant="secondary" asChild><a href={o.docsUrl} target="_blank" rel="noreferrer"><ExternalLink />Full reference (OpenAPI)</a></Button>
          </div>
          {!o.https && <div className="mt-2 flex items-start gap-1.5 text-xs text-warning"><AlertTriangle className="mt-px size-3.5 shrink-0" aria-hidden /><span>This address is not https, so it only works on this computer or network. Ask whoever hosts Janus for your company to give it a public https address before other systems call it.<details className="mt-1 text-muted-foreground"><summary className="cursor-pointer">For your IT person</summary>Set JANUS_PUBLIC_API_URL on the Janus server to the public https address of the API.</details></span></div>}
          <p className="mt-3 text-sm text-muted-foreground">The machine-readable description is at <code className="font-mono text-xs">{o.openapiUrl}</code>; tools like Postman can import it.</p>
        </SectionCard>

        <SectionCard title="Signing in" description="Send the key in the Authorization header. Keep it on your server, never in a web page or app that others can open.">
          <Code>{`export JANUS_API_KEY="janus_sk_..."\n\ncurl ${auth} \\\n  "${base}/leads?limit=25"`}</Code>
          <ul className="mt-3 list-disc pl-5 text-sm text-muted-foreground">
            <li><b>401</b> <code className="font-mono text-xs">invalid_api_key</code>: the key is wrong, expired or revoked.</li>
            <li><b>403</b> <code className="font-mono text-xs">insufficient_scope</code>: the key was not given that area (for example, it only reads leads).</li>
            <li><b>403</b> <code className="font-mono text-xs">field_read_only</code>: the role of the person who made the key may not change that field. Fields their role hides are left out of every answer, as on their screen.</li>
            <li><b>429</b> <code className="font-mono text-xs">rate_limited</code>: more than {o.ratePerMinute} requests in a minute with one key. Wait a minute and try again.</li>
            <li>Every error is <code className="font-mono text-xs">{`{"error": {"code": "...", "message": "..."}}`}</code>, with a message you can show to a person.</li>
          </ul>
        </SectionCard>

        <SectionCard title="Lists and pages" description="Lists come 25 at a time by default (up to 100). Pass nextCursor back to get the next page; it is null on the last page.">
          <Code>{`curl ${auth} \\\n  "${base}/leads?limit=100&stage=new&q=sharma"\n\n# {"data": [...], "nextCursor": "YWZ0ZXI6MTIz"}\n\ncurl ${auth} \\\n  "${base}/leads?limit=100&cursor=YWZ0ZXI6MTIz"`}</Code>
          <p className="mt-2 text-sm text-muted-foreground">Filters: leads by <code className="font-mono text-xs">stage</code>, <code className="font-mono text-xs">source</code>, <code className="font-mono text-xs">owner_id</code> and <code className="font-mono text-xs">q</code>; deals by <code className="font-mono text-xs">stage</code>, <code className="font-mono text-xs">status</code> (open, won, lost), <code className="font-mono text-xs">owner_id</code> and <code className="font-mono text-xs">q</code>; customers by <code className="font-mono text-xs">q</code>, <code className="font-mono text-xs">owner_id</code> and <code className="font-mono text-xs">include_archived</code>; tasks by <code className="font-mono text-xs">assignee_id</code>, <code className="font-mono text-xs">due_from</code> and <code className="font-mono text-xs">due_to</code> (India dates), <code className="font-mono text-xs">done</code>, <code className="font-mono text-xs">kind</code>, <code className="font-mono text-xs">lead_id</code>, <code className="font-mono text-xs">deal_id</code> and <code className="font-mono text-xs">customer_id</code>; quotes by <code className="font-mono text-xs">deal_id</code>, <code className="font-mono text-xs">status</code> and <code className="font-mono text-xs">q</code>.</p>
        </SectionCard>

        <SectionCard title="Leads" description="Needs leads:read to read and leads:write to add or change.">
          <Code>{`# Add a lead. Send the same Idempotency-Key when you retry, so it is never added twice.\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -H "Idempotency-Key: website-enquiry-8841" \\\n  -d '{"name": "Rakesh Gupta", "phone": "+91 98111 22334", "email": "rakesh@guptasteels.in", "company": "Gupta Steels", "requirement": "500 m MS pipe, 2 inch"}' \\\n  "${base}/leads"\n\n# One lead\ncurl ${auth} "${base}/leads/123"\n\n# Change only what you send\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"stage": "contacted"}' \\\n  "${base}/leads/123"`}</Code>
          <p className="mt-2 text-sm text-muted-foreground">A customer who already has an open lead is refused with 409 <code className="font-mono text-xs">duplicate_contact_leads</code>; send <code className="font-mono text-xs">{`"skipDuplicateCheck": true`}</code> when it really is a separate enquiry. A returning customer with no open lead gets a new lead on their existing record: the name and company Janus already has are kept, and what you send only fills them in when empty.</p>
        </SectionCard>

        <SectionCard title="Deals" description="Needs deals:read to read and deals:write to add or change. Amounts are in rupees.">
          <Code>{`# A deal from a lead (the lead becomes converted)\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"leadId": "123", "name": "MS pipes, March order", "amount": "245000.00", "expectedCloseAt": "2026-12-31"}' \\\n  "${base}/deals"\n\n# Mark it won\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"stage": "won"}' \\\n  "${base}/deals/45"\n\n# Lost needs a reason category\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"stage": "lost", "lostCategory": "price", "lostReason": "Went with a cheaper supplier"}' \\\n  "${base}/deals/45"`}</Code>
        </SectionCard>

        <SectionCard title="Customers" description="Needs customers:read to read and customers:write to add or change.">
          <Code>{`curl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -H "Idempotency-Key: tally-ledger-5521" \\\n  -d '{"name": "Sharma Textiles", "phone": "+91 98222 00001", "company": "Sharma Textiles Pvt Ltd", "email": "accounts@sharmatextiles.in"}' \\\n  "${base}/customers"\n\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"company": "Sharma Textiles and Sons"}' \\\n  "${base}/customers/88"`}</Code>
        </SectionCard>

        <SectionCard title="Tasks and activities" description="Needs tasks:read to read and tasks:write to add, change or complete. Times are ISO 8601 with a timezone.">
          <Code>{`# A to-do on a deal, due tomorrow at 11 am India time\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -H "Idempotency-Key: erp-followup-3391" \\\n  -d '{"kind": "task", "subject": "Call back about the revised rate", "dealId": "45", "dueAt": "2026-12-01T11:00:00+05:30", "priority": "high"}' \\\n  "${base}/tasks"\n\n# Still to do this week\ncurl ${auth} \\\n  "${base}/tasks?done=false&due_from=2026-11-30&due_to=2026-12-06"\n\n# Mark it done (sends the task.completed webhook)\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"outcome": "completed", "note": "Agreed at 2% less"}' \\\n  "${base}/tasks/310/complete"`}</Code>
          <p className="mt-2 text-sm text-muted-foreground">A call, meeting or note needs a <code className="font-mono text-xs">contactId</code> (the customer); send <code className="font-mono text-xs">{`"done": true`}</code> to log one that already happened. <code className="font-mono text-xs">PATCH /tasks/310</code> changes only what you send.</p>
        </SectionCard>

        <SectionCard title="Quotes" description="Needs quotes:read to read and download the PDF, and quotes:write to draft, change and send. Amounts are in rupees; Janus works out the GST.">
          <Code>{`# Draft a quote from the deal's line items\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -H "Idempotency-Key: erp-quote-45-1" \\\n  -d '{"dealId": "45", "validUntil": "2026-12-15"}' \\\n  "${base}/quotes"\n\n# Change the draft's lines (they replace the old ones)\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"lockVersion": 1, "lines": [{"description": "MS pipe 2 inch", "hsn": "7306", "unit": "MTR", "quantity": "500", "unitPrice": "410.00", "discountKind": "pct", "discountValue": "5", "gstRate": "18"}]}' \\\n  "${base}/quotes/72"\n\n# Email the customer the link and PDF from your connected inbox\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -H "Idempotency-Key: erp-quote-72-send" \\\n  -d '{"channel": "email"}' \\\n  "${base}/quotes/72/send"\n\n# Download the PDF\ncurl ${auth} -o quote.pdf "${base}/quotes/72/pdf"`}</Code>
          <ul className="mt-2 list-disc pl-5 text-sm text-muted-foreground">
            <li>The same rules as in Janus: a discount above the owner&apos;s limit is approved in Janus before the quote can go (409 <code className="font-mono text-xs">approval_needed</code>), every line needs an HSN or SAC code (422 <code className="font-mono text-xs">hsn_missing</code>), and a sent quote can no longer be changed (409 <code className="font-mono text-xs">quote_not_draft</code>).</li>
            <li>Email needs an inbox connected in Janus; without one the answer is 409 <code className="font-mono text-xs">no_email_inbox</code>. Send <code className="font-mono text-xs">{`"channel": "manual"`}</code> to get the customer&apos;s link and share it yourself.</li>
            <li>With an Idempotency-Key, a retried new quote or send never makes a second quote or a second email: the first answer comes back.</li>
          </ul>
        </SectionCard>

        <SectionCard title="Webhooks Janus sends you" description="Each is a POST with a JSON body. Answer with any 2xx code within 10 seconds; Janus tries a busy or unreachable address again later.">
          <ul className="mb-3 grid gap-1 text-sm sm:grid-cols-2">{o.events.map((item) => <li key={item.id}><code className="font-mono text-xs">{item.id}</code> <span className="text-muted-foreground">{item.label}</span></li>)}</ul>
          <Code>{`POST /your-path\nContent-Type: application/json\nX-Janus-Event: lead.created\nX-Janus-Delivery: evt_5f0c…        (the same on every try: ignore repeats)\nX-Janus-Timestamp: 1764488400\nX-Janus-Signature: sha256=9a1e…\n\n{"id": "evt_5f0c…", "type": "lead.created", "createdAt": "2026-11-30T10:20:00+00:00", "test": false,\n "data": {"lead": {"id": "123", "stage": "new", …}, "customer": {"id": "88", "name": "Rakesh Gupta", …}}}`}</Code>
          <p className="mt-3 text-sm text-muted-foreground">Check the signature before you trust the body: an HMAC-SHA256 of the timestamp, a dot and the raw body, with the webhook&apos;s signing secret. Refuse a timestamp more than five minutes old.</p>
          <div className="mt-2 grid gap-3 lg:grid-cols-2">
            <Code>{`// Node.js (Express: use express.raw() for this route)\nconst crypto = require("crypto");\nfunction fromJanus(req, secret) {\n  const ts = req.get("X-Janus-Timestamp");\n  const sent = req.get("X-Janus-Signature") || "";\n  if (Math.abs(Date.now() / 1000 - Number(ts)) > 300) return false;\n  const mac = crypto.createHmac("sha256", secret)\n    .update(ts + "." + req.body).digest("hex");\n  const want = Buffer.from("sha256=" + mac);\n  const got = Buffer.from(sent);\n  return got.length === want.length && crypto.timingSafeEqual(got, want);\n}`}</Code>
            <Code>{`# Python\nimport hashlib, hmac, time\n\ndef from_janus(headers, raw_body: bytes, secret: str) -> bool:\n    ts = headers["X-Janus-Timestamp"]\n    if abs(time.time() - int(ts)) > 300:\n        return False\n    mac = hmac.new(secret.encode(), ts.encode() + b"." + raw_body,\n                   hashlib.sha256).hexdigest()\n    return hmac.compare_digest("sha256=" + mac,\n                               headers["X-Janus-Signature"])`}</Code>
          </div>
        </SectionCard>
      </>}
    </div>
  </div>;
}
