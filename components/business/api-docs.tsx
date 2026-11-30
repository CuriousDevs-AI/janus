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
      description="Read and change your leads, deals and customers from your own software, and check the webhooks Janus sends you."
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
          {!o.https && <p className="mt-2 flex items-start gap-1.5 text-xs text-warning"><AlertTriangle className="mt-px size-3.5 shrink-0" aria-hidden />This address is not https, so it only works on this computer or network. Whoever runs Janus for your company sets the public address (JANUS_PUBLIC_API_URL) before other systems can call it.</p>}
          <p className="mt-3 text-sm text-muted-foreground">The machine-readable description is at <code className="font-mono text-xs">{o.openapiUrl}</code>; tools like Postman can import it.</p>
        </SectionCard>

        <SectionCard title="Signing in" description="Send the key in the Authorization header. Keep it on your server, never in a web page or app that others can open.">
          <Code>{`export JANUS_API_KEY="janus_sk_..."\n\ncurl ${auth} \\\n  "${base}/leads?limit=25"`}</Code>
          <ul className="mt-3 list-disc pl-5 text-sm text-muted-foreground">
            <li><b>401</b> <code className="font-mono text-xs">invalid_api_key</code>: the key is wrong, expired or revoked.</li>
            <li><b>403</b> <code className="font-mono text-xs">insufficient_scope</code>: the key was not given that area (for example, it only reads leads).</li>
            <li><b>429</b> <code className="font-mono text-xs">rate_limited</code>: more than {o.ratePerMinute} requests in a minute with one key. Wait a minute and try again.</li>
            <li>Every error is <code className="font-mono text-xs">{`{"error": {"code": "...", "message": "..."}}`}</code>, with a message you can show to a person.</li>
          </ul>
        </SectionCard>

        <SectionCard title="Lists and pages" description="Lists come 25 at a time by default (up to 100). Pass nextCursor back to get the next page; it is null on the last page.">
          <Code>{`curl ${auth} \\\n  "${base}/leads?limit=100&stage=new&q=sharma"\n\n# {"data": [...], "nextCursor": "YWZ0ZXI6MTIz"}\n\ncurl ${auth} \\\n  "${base}/leads?limit=100&cursor=YWZ0ZXI6MTIz"`}</Code>
          <p className="mt-2 text-sm text-muted-foreground">Filters: leads by <code className="font-mono text-xs">stage</code>, <code className="font-mono text-xs">source</code>, <code className="font-mono text-xs">owner_id</code> and <code className="font-mono text-xs">q</code>; deals by <code className="font-mono text-xs">stage</code>, <code className="font-mono text-xs">status</code> (open, won, lost), <code className="font-mono text-xs">owner_id</code> and <code className="font-mono text-xs">q</code>; customers by <code className="font-mono text-xs">q</code>, <code className="font-mono text-xs">owner_id</code> and <code className="font-mono text-xs">include_archived</code>.</p>
        </SectionCard>

        <SectionCard title="Leads" description="Needs leads:read to read and leads:write to add or change.">
          <Code>{`# Add a lead. Send the same Idempotency-Key when you retry, so it is never added twice.\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -H "Idempotency-Key: website-enquiry-8841" \\\n  -d '{"name": "Rakesh Gupta", "phone": "+91 98111 22334", "email": "rakesh@guptasteels.in", "company": "Gupta Steels", "requirement": "500 m MS pipe, 2 inch"}' \\\n  "${base}/leads"\n\n# One lead\ncurl ${auth} "${base}/leads/123"\n\n# Change only what you send\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"stage": "contacted"}' \\\n  "${base}/leads/123"`}</Code>
          <p className="mt-2 text-sm text-muted-foreground">A customer who already has an open lead is refused with 409 <code className="font-mono text-xs">duplicate_contact_leads</code>; send <code className="font-mono text-xs">{`"skipDuplicateCheck": true`}</code> when it really is a separate enquiry.</p>
        </SectionCard>

        <SectionCard title="Deals" description="Needs deals:read to read and deals:write to add or change. Amounts are in rupees.">
          <Code>{`# A deal from a lead (the lead becomes converted)\ncurl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"leadId": "123", "name": "MS pipes, March order", "amount": "245000.00", "expectedCloseAt": "2026-12-31"}' \\\n  "${base}/deals"\n\n# Mark it won\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"stage": "won"}' \\\n  "${base}/deals/45"\n\n# Lost needs a reason category\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"stage": "lost", "lostCategory": "price", "lostReason": "Went with a cheaper supplier"}' \\\n  "${base}/deals/45"`}</Code>
        </SectionCard>

        <SectionCard title="Customers" description="Needs customers:read to read and customers:write to add or change.">
          <Code>{`curl -X POST ${auth} \\\n  -H "Content-Type: application/json" \\\n  -H "Idempotency-Key: tally-ledger-5521" \\\n  -d '{"name": "Sharma Textiles", "phone": "+91 98222 00001", "company": "Sharma Textiles Pvt Ltd", "email": "accounts@sharmatextiles.in"}' \\\n  "${base}/customers"\n\ncurl -X PATCH ${auth} \\\n  -H "Content-Type: application/json" \\\n  -d '{"company": "Sharma Textiles and Sons"}' \\\n  "${base}/customers/88"`}</Code>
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
