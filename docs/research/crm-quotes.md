# CRM Quotes: audit, market research, and finished-feature scope

Date: 2026-11-29 · Branch audited: `qa/20261127-2214` @ 04524b9 · No code changed.

Scope: quotations made from deals. Covers line items, GST, discounts, versions, statuses, delivery, customer acceptance, the printed document, and conversion to a Finance invoice.

---

## 0. Verdict in one paragraph

The core works. A quote is copied from the deal's pricing lines, and GST is worked out in integer paise exactly as Finance does it, so quote and invoice totals always match. CGST+SGST vs IGST comes from the seller and buyer GSTIN or state. Numbering is race-safe (advisory lock), a revision keeps a JSON snapshot, accepting wins the deal, and an accepted quote becomes exactly one invoice. Visibility follows CRM scope, and RLS covers all three tables. Everything after "make the quote" is manual or missing:

- "Send" only flips a flag.
- Nothing is delivered from Janus.
- The customer cannot see or accept anything online.
- Nothing expires on its own.
- There is no discount control.
- The printed document reads live company and customer data, so it is not frozen.
- Its date moves every time the status changes.

Two flows dead-end with no way out:

1. An accepted quote with a missing HSN can never be invoiced.
2. Reopening a deal won from a quote locks the deal out of ever accepting another quote.

The GST slab list is also out of date since the 22 Sep 2025 rate change. These are the P0s.

---

## 1. Code audit

### 1.1 What works end to end (verified by reading code and tests)

| Capability | Where | Notes |
|---|---|---|
| Make quote from deal items | `crm/quotes.py:250-294` | Refused on won/lost deal (`:255`), no items (`:258`), or unknown place of supply (`:263`). Copies items into `crm_quote_items` (`:211-234`). |
| GST maths in paise | `crm/gst.py:89-128` | Rate after discount rounded to paise (`:89-91`), line taxable = qty × rate rounded (`:114-115`), tax per line at slab, rounded (`:124`). Discount is applied **before** tax, which is correct. Same algorithm as `finance/records.py:139-150`. |
| Intra vs inter state | `gst.py:66-82`, `quotes.py:191-208` | State code from GSTIN prefix, else state name/alias. Unknown on either side means a person must choose (`deal-quotes.tsx:340-357`). Nothing is guessed. |
| Buyer GST source | `quotes.py:182-188` | Account GSTIN/POS first, else the contact's own. |
| Numbering | `quotes.py:237-247` | `pg_advisory_xact_lock` per tenant, then `Q-%04d`. Unique constraint `uq_crm_quotes_number`. |
| Status machine | `quotes.py:36-42, 297-361` | draft→sent/accepted/rejected; sent→accepted/rejected/expired; terminal states are final. UI mirrors it (`deal-quotes.tsx:32-38`, `quotes/page.tsx:29-35`). |
| Accept wins the deal | `quotes.py:312-342` | One accepted per deal, checked in code (`:316-326`) and by the partial unique index `uq_crm_quotes_one_accepted` (`0129_deals_and_quotes.py:86-90`). Deal amount is set to quote taxable value with history (`amount_from_quote`). |
| Revise | `quotes.py:364-445` | Snapshot to `crm_quote_versions` (`:382-412`), re-copies current deal items, bumps version, resets to draft. Same number with "revision N" on the print. |
| Version history UI | `quotes/page.tsx:387-424` | Shows status, total and item count per snapshot. No line diff. |
| Invoice from accepted quote | `finance/records.py:515-576`, `crm/overview.py:545-590` | Needs `billing:manage`. Idempotent per quote (`:527-533`, key `quote:{id}`, unique `uq_finance_invoices_quote`). Lines carry HSN and rate after discount. Totals equal the quote by construction. |
| Printed document | `app/print/quotes/[id]/page.tsx` | Seller and buyer blocks, HSN/SAC, GST split, amount in words (Indian lakh/crore, paise; `lib/amount-words.ts`). Shows "not recorded" rather than inventing missing details, which matches the memory rule. |
| Tenancy | `0121_rls_for_newer_tenant_tables.py:50-51,73-118` | `crm_quotes` and `crm_quote_versions` are tenant-RLS. `crm_quote_items` has no `tenant_id`, so its policy is `EXISTS (crm_quotes)`. |
| CRM scope | `quotes.py:140-175` | Every read and write is filtered by `crm_scope(...).deals()`. A rep gets 404 on another rep's quote document (test `test_crm_deals_quotes.py:410`). |
| Audit + deal timeline | `quotes.py:282,349,433`; `crm/deals.py:416` | quote.created / status_changed / revised appear on the deal timeline. |
| Tests | `backend/tests/test_crm_deals_quotes.py:129-410` | 6 quote tests: GST within and across states, status rules plus win, revise uses current items, invoice equals quote and is unique, HSN needed, document shows only recorded data plus rep 404. |

### 1.2 Broken flows (P0 bugs)

1. **HSN dead-end: an accepted quote can never be invoiced.**
   - Accept allows lines with no HSN (`quotes.py:312-342`; the UI only warns, `deal-quotes.tsx:367-371`).
   - The invoice then refuses with "revise the quote and accept it again" (`finance/records.py:538-545`).
   - Revise refuses accepted quotes (`quotes.py:369-370`) and won deals (`:372-373`).
   - So that customer's invoice can only be made by hand. The test `test_an_invoice_needs_hsn_codes` (`:266-288`) asserts the refusal and so locks the dead-end in.
2. **Reopening a deal won from a quote locks quoting.**
   - Reopen (`crm/deals.py:376-397`) does not touch the accepted quote.
   - Items become editable, but any new quote's accept fails `quote_already_accepted` (`quotes.py:323-326`) and the old quote cannot be revised (`:369`).
   - The only way out is a database edit.
3. **Printed date moves.**
   - The document "Date" is `updatedAt ?? createdAt` (`print/quotes/[id]/page.tsx:74`).
   - `updated_at` changes on sent, accepted, rejected and revise (`quotes.py:347,431`).
   - A PDF saved on Monday and re-saved on Thursday shows different dates for the same version. There is no `issued_on` column.
4. **The document is not frozen.**
   - `document()` reads the seller (`portfolio/overview.py:24-39`) and buyer (`quotes.py:480-506`) live at print time.
   - Snapshots (`quotes.py:387-409`) store no party details, no terms version and no HSN summary.
   - If the company address or customer GSTIN changes, every old and accepted quote reprints differently. There is no record of what the customer actually saw.
5. **GST slabs are out of date.**
   - `GstSlab = Literal[0,3,5,12,18,28]` (`crm/schemas.py:24`, `gst.py:12`, `lib/api/types.ts:431`).
   - From 22 Sep 2025 the main slabs are 5/18 plus a 40% demerit slab. 12% and 28% are largely gone (28% is kept for tobacco until cess ends), and 3%/0.25% stay for bullion and diamonds.
   - The 40% rate cannot be entered at all. `DealItem.gst_rate` is `Integer` (`crm/models.py` DealItem), so 0.25/1.5 cannot be stored either.
   - Sources: [PIB](https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/sep/doc202594628401.pdf), [ClearTax](https://cleartax.in/s/next-generation-gst-reforms), [Tally](https://tallysolutions.com/gst/new-gst-rates-september-2025-business-impact/).
   - The same list is used by Finance, so change both together.
6. **"Send" sends nothing.**
   - `PATCH status=sent` only sets `sent_at` (`quotes.py:344-346`).
   - The list page labels it "Send" (`quotes/page.tsx:253-256`). The deal tab says "Mark sent", which is honest.
   - The only delivery path is browser Print → Save PDF → attach by hand (`print/...:57`).

### 1.3 Correctness gaps (GST and money)

- **Odd paisa: CGST ≠ SGST.**
  - Tax is summed and halved, and the odd paisa goes to SGST (`gst.py:125-127`; same in `finance/records.py:147-149`).
  - By law CGST and SGST are each rate/2 on the same taxable value, so they must be equal. Standard practice (Tally, Zoho Books) computes each half per line at rate/2 and rounds each, so the total tax may differ by 1 paisa from the rate × taxable value.
  - Change quote and invoice together, with a migration note that old documents keep their stored figures.
- **No rate-wise / HSN-wise tax summary** on the document. Indian B2B quotes and invoices show taxable, CGST, SGST and IGST per rate (and per HSN for GSTR-1 Table 12). Mixed-rate quotes today show one CGST and SGST line pair with no rate.
- **No quote-level discount, no other charges (freight/packing), no round-off, no TCS, no cess.** Only a per-line discount (0–100 %, `DealItem` check constraint). Freight under GST takes the rate of the principal supply (composite supply), so it must be a taxable line, not an untaxed add-on.
- **No supply type.** SEZ (with or without payment), export (LUT) and deemed export are all IGST or zero-rated even within the same state. `same_state` is the only switch (`quotes.py:260-268`). B2C vs B2B is not recorded.
- **Place of supply is shown only as the buyer state name** (`print/...:81-86`), with no code. Shipping address (which decides POS for goods) is not modelled. `CrmAccount` has only `gstin` and `place_of_supply`, with no billing or shipping address.
- **Revise keeps an old `same_state`.** It recomputes only when it is `None` (`quotes.py:418-425`). If the customer's GSTIN was corrected after v1, v2 keeps the wrong split.
- **No unit of measure on lines.** `CrmProduct.unit` exists but is not carried to deal or quote items. UQC is expected on GST documents.
- **Money stored as `Numeric(14,2)` rupees** on quotes and items (`crm/models.py` CrmQuote and CrmQuoteItem). Finance stores `*_paise` BigInteger. Converting at the boundary (`crm/overview.py:582` `int(quote.total*100)`) is fine today, but it adds conversions.
- **Client preview uses float maths** (`components/crm/deal-items.tsx:17-21`). It is display only and the server decides, but the preview can differ by a paisa in edge cases.
- **Validity is not checked.**
  - `validUntil` may be in the past on create or revise (`schemas.QuoteCreateIn:801`).
  - A quote past validity can still be accepted (`quotes.py:312`). The UI only shows a "Past validity" badge (`deal-quotes.tsx:146,162`).
- **Revise cannot clear notes.** Notes change only when non-empty (`quotes.py:426-427`).
- **Invoice from quote drops the buyer's GST identity** (Finance gap, flagged for that area): `InvoiceCreate` (`finance/records.py:51-60`) has no buyer GSTIN, POS, or account name. The customer comes from `Contact.company`, not `CrmAccount.name` (`crm/overview.py:554,579`).

### 1.4 Numbering

- `Q-0001` is per tenant forever. There is no financial-year series and no prefix setting.
- `_next_number` scans every number (`quotes.py:243-246`). This is O(n) but safe. Replace it with a counter row (`crm_quote_series`, FY-aware) under the same lock.
- A revision keeps the number, which is good. Show `Q-0007 Rev 2` everywhere, including in the PDF filename.

### 1.5 Permissions and approval

- Anyone with `leads:write` (the default "agent" role, `org/service.py:96`) on a visible deal can:
  - give any discount up to 100 %;
  - mark a never-sent draft as accepted, which wins the deal and sets its amount;
  - mark accepted on a quote past validity.
- No `quotes:approve` permission, no discount rule, no approval state.
- Acceptance stores no evidence: no who, how, or customer message link. The audit has only the actor and status.
- The nav item needs `leads:write` (`lib/nav-config.ts:80`), but the API lets `leads:read_own` read quotes (`crm/router.py:49,892`). Read-only users can open `/quotes` by URL but have no menu entry.
- Raise invoice correctly needs `billing:manage` (`deals/[id]/page.tsx:622`).

### 1.6 Tenancy

- RLS is present on all three tables.
- `crm_quote_items` has no `tenant_id`, so its policy is a correlated `EXISTS` (`0121:111-118`). That is correct but is the one non-uniform table. Add `tenant_id` with the composite FK `(tenant_id, quote_id)` when lines are reworked (P0 migration below).
- `list_versions` has no explicit tenant filter (`quotes.py:452-458`). RLS and the prior `_visible` check cover it. Add the filter for belt and braces.

### 1.7 Missing jobs and automation

- Worker lanes have no quote job (`worker/main.py:35-52`). Nothing expires, reminds or renders.
- The automation engine has no quote triggers (`business/engine.py:69-79`: lead_created … deal_reopened, chat_*) and no `quote` record for `{{quote.*}}` tokens (`:152-170`).

### 1.8 UI gaps

**`/quotes` list (`app/(app)/quotes/page.tsx`)**
- Money is shown in compact form (`formatCurrencyINR` default compact, `lib/utils.ts:8-20`). Taxable, GST, total and even preview **unit prices** read like "₹1.2K", and values under ₹1000 print raw (`₹999.5`). This is wrong on a priced document (`:232-234, 322-325`). Use `rupees()` from `deal-quotes.tsx:20`.
- Stat cards add up every quote, so value is double-counted when a deal has several quotes (`:77-86`). The "Rejected" card's detail repeats the win rate (`:141`).
- Search covers only number and notes, not customer or deal (`:66`).
- "Valid until" shows a raw ISO string (`:244`).
- Accept is offered even when the deal is closed (`:258-262`). The deal tab hides it (`deal-quotes.tsx:221`).
- No "Raise invoice", no "New quote" (it relies on the empty state's text), no pagination (server cap 500 at `quotes.py:174`, silently cut), and no owner filter.
- Phone layout: a 9-column table, a 5-card stat grid that stacks to 5 tall cards, and a `w-60` search plus 6 status chips. There is no card layout below `sm`.

**Deal tab (`components/deals/deal-quotes.tsx`)**
- Good states: loading, error, empty, no-items hint, unknown-GST explanation.
- Missing: version history (only on `/quotes`), a link to the invoice (shows the number only, `:239-243`), a send dialog, an approval state, and viewed/accepted-by details.

**Print page**
- Not mobile-safe: an 8-column table inside `p-8` at 375 px overflows.
- Missing:
  - logo (`PortfolioLogo` exists in `portfolio/models.py:228`)
  - seller PAN (`CompanyRegistration.pan` exists)
  - buyer address
  - bank or UPI details
  - "for <Company>, Authorised Signatory"
  - terms as a structured section
  - rate-wise tax summary
  - page footer with number and page X/Y
  - "Revision N supersedes …"

**Products page (`app/(app)/products/page.tsx`)**
- Has HSN and GST slab, but uses the stale slab list.
- Has no HSN search master, and `unit` is not used downstream.

### 1.9 Stubs, fakes and demo data

None in the quote path. All figures come from the database, and missing seller details say "not recorded" (`print/...:28,32`). The proxy area file `lib/api/routes/quotes.ts` is an empty array. Quote routes live in the main allowlist (`app/api/backend/[...path]/route.ts:27`: `quotes(\/\d+(\/(revise|versions|document))?)?`). New endpoints must be added to `quotesRoutes`, not to the main regex.

### 1.10 Missing tests

- Rep scope on `GET /quotes`, `PATCH`, `/revise`, `/versions` and `POST /deals/{id}/quote` for another rep's deal. Only `/document` is tested.
- Concurrent create: 20 parallel posts give 20 distinct numbers.
- Rounding table tests: 0.5-paisa line, 33.33 % discount, qty 0.01, mixed slabs, an odd-paisa CGST/SGST case, and a 1 crore line.
- Reopen deal with an accepted quote (bug 2).
- Accept past validity, accept with missing HSN (bug 1), revise recomputes `same_state`.
- e2e: none. `.test/e2e/journeys` has no quote journey.

---

## 2. Market research

| Product | What matters for Janus |
|---|---|
| **Zoho Books / Invoice (India)** | Customer accepts or declines from the portal or from a **public link**. The link is off by default and switched on in Settings → Quotes; the seller gets email and in-app alerts. An accepted quote can auto-convert to a draft invoice, or convert and email it. Approval workflows for quotes exist. Quote → sales order → invoice, and quote marked "Invoiced". ([Zoho KB: accept/decline](https://www.zoho.com/in/books/kb/quotes/allow-your-customers-to-accept-decline-your-quotes.md), [Zoho Books quote prefs](https://www.zoho.com/books/help/quote/preferences.md), [Zoho ERP quote ops](https://www.zoho.com/en-in/erp/help/sales/quotes/quote-operations.html)) |
| **Zoho CRM** | Discount-tiered approvals: small discounts auto-approve, bigger ones go to a manager, the largest to a VP. A function computes the effective discount, then the approval engine locks the record and keeps history. ([Kaizen 230](https://help.zoho.com/portal/zh/community/topic/kaizen-230-smart-discount-based-quote-approvals-using-crm-functions-and-approval-process?page=31)) |
| **HubSpot Quotes** | Template-driven quotes with a default expiration. E-signature with countersigners. Payment links (a paid quote no longer expires; all signers must sign to stop expiry). Approval properties for quote approvals. ([create & send](https://knowledge.hubspot.com/quotes/create-and-send-quotes), [e-signatures](https://knowledge.hubspot.com/quotes/use-e-signatures-with-quotes), [approval use cases](https://knowledge.hubspot.com/quotes/quote-approval-use-cases-and-commonly-used-properties)) |
| **Salesforce CPQ** | Advanced Approvals: rules with conditions, tiered by discount (for example ≤10 % none, 10–30 % manager, >30 % VP). Decide line-max vs blended discount, and preview the approval chain. ([Trailhead](https://trailhead.salesforce.com/content/learn/modules/advanced-approvals-for-admins/manage-approval-logic-with-approval-rules-conditions-and-variables)) |
| **Freshsales CPQ** | Document templates with signature blocks, e-sign via built-in Dropbox Sign, signing order, real-time status. ([Freshworks e-sign](https://crmsupport.freshworks.com/support/solutions/articles/50000005700-how-to-add-esignatures-to-quotes-), [CPQ](https://freshworks.com/crm/features/cpq)) |
| **Refrens** (Indian SMB) | One-click acceptance link where the client enters an email to accept. DSC/Aadhaar eSign. Send from your own WhatsApp number. **Automatic reminders by email or WhatsApp, only when a valid-till date is set.** One-click quote → invoice. ([accept](https://help.refrens.com/en/article/how-to-enable-your-clientsvendors-to-accept-your-documents-in-1-click-1pjam21/), [reminders](https://help.refrens.com/en/article/how-to-send-automated-reminders-for-quotations-pde0uy/), [WhatsApp](https://help.refrens.com/en/article/how-to-send-documents-from-your-own-whatsapp-number-1lyfn1j/), [eSign](https://feedback.refrens.com/announcements/digitally-sign-documents-on-refrens-with-dsc-certified-esign-1)) |
| **Vyapar** | Estimate shared as PDF on WhatsApp, email or SMS. One-click estimate → GST invoice. No online acceptance found. ([Vyapar estimate](https://vyaparapp.in/free/invoicing-software/estimate)) |
| **Odoo** | Online customer approval on a quotation, by signature and/or payment. ([Odoo book](https://odoobook.readthedocs.io/en/latest/sales/online_customer_approval_on_quotation.html)) |
| **Tally** | Quotation guidance: seller and buyer with GSTINs, unique number and date, validity, HSN/SAC per line, payment and delivery terms, T&C, authorised signatory. No legal validity period; SMEs use 15–30 days. ([Tally: how to write a quotation](https://tallysolutions.com/business-guides/how-to-write-quotation/)) |

**Indian norms that apply to a quotation**
- A quotation or proforma is not a tax document. Rule 46 fields are for the tax invoice ([Tally on GST invoice fields](https://tallysolutions.com/gst/gst-invoice-format-mandatory-fields-rules-and-examples-for-businesses/), [ClearTax](https://cleartax.in/s/invoicing-under-gst/)). Indian buyers still expect the quote to mirror the invoice, so the invoice can be checked against it:
  - seller name, address, GSTIN, PAN
  - buyer name, address, GSTIN, place of supply with state code
  - number, date, validity
  - HSN/SAC (4-digit up to ₹5 Cr turnover, 6-digit above), qty and UQC, rate, discount, taxable value, rate-wise CGST/SGST/IGST
  - total in figures and words
  - terms (payment, delivery, warranty, jurisdiction)
  - bank or UPI details for advance
  - "For <Company> – Authorised Signatory"
  - "This is a quotation, not a tax invoice"
- Bank details are customary, not mandatory. **Never invent them.** Show them only if recorded (consistent with the memory rule "never invent seller GST details").
- **Online acceptance is legally sound.** IT Act s.10A: a contract is not unenforceable merely because acceptance was electronic. Proof is by electronic record (Evidence Act s.65B, now BSA 2023 s.63). Record the name typed, the email/phone verified, IP, user agent, timestamp, and a document hash, with explicit assent to the terms. ([Mondaq](https://www.mondaq.com/india/contracts-and-commercial-law/699022/validity-of-electronic-contracts-in-india), [iPleaders](https://blog.ipleaders.in/validity-and-enforceability-of-electronic-contracts/))
- **WhatsApp delivery:**
  - Inside the 24 h window, send a document message (`_require_window`, `whatsapp/service.py:878-884`).
  - Outside the window, send an approved **utility** template with a DOCUMENT (PDF) header. Marketing wording gets it re-categorised as marketing. ([Meta utility templates](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/utility-templates/utility-templates), [components](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/components))
- The Janus backlog already asks for this: CS-5, CO-1 (WhatsApp-native quote), CO-3, CO-4 (HSN master and UoM), CO-10 (open tracking), CP-10 (quote sent → Proposal stage) in `qa-kit/memory/backlog.md:37,144-153,169`.

---

## 3. Proposal: the finished Quotes feature

Principles:
- One renderer for screen, PDF and public view.
- Every sent version is an immutable, hashed record.
- Money in paise BigInteger.
- Quote GST changes land in `crm/gst.py` and `finance/records.py` in the same PR, sharing one function (move `_totals` to `core/money.py` or import `crm.gst`) so they can never drift.

Migrations start at `0137`.

### Delete or merge

- **Merge** `NEXT` in three places (`quotes.py:36`, `deal-quotes.tsx:32`, `quotes/page.tsx:29`) into one:
  - The server returns `allowedActions: string[]` on `QuoteOut`.
  - The UI renders only those actions.
  - Delete both front-end maps.
- **Merge** `finance/records.py:_totals` and `crm/gst.totals` into one `core/money.gst_totals(lines, supply)`. Both call it.
- **Replace** the React tax table in `app/print/quotes/[id]/page.tsx` with the server-rendered document (P0-4). Keep the route as the in-app viewer.
- **Replace** `formatCurrencyINR` (compact) with `rupees()` everywhere on quote screens.
- **Delete** the list page's duplicate "Rejected → win rate" detail and the all-quotes value sum. Replace them with "open pipeline value = latest version of each open quote per deal".
- **Rename** the list "Send" button to "Send…" and make it open the real send dialog. Keep "Mark as sent (outside Janus)" as a secondary choice inside it.
- **Rewrite** `test_an_invoice_needs_hsn_codes` to the new rule: accept refuses without HSN, and HSN can be fixed on an accepted quote.

---

### P0: make it correct, deliverable and acceptable

#### P0-1 Fix the two dead-ends and validity

**User stories**
- "As finance, when an accepted quote lacks HSN I can add the code and invoice it."
- "As a manager, when I reopen a deal won from a quote, I can quote again."

**Rules**
- `send` and `accept` are refused with `hsn_missing` (listing lines) when the seller is GST-registered (`ComplianceProfile.gstin` present) and any line lacks HSN/SAC.
- New `PATCH /v1/quotes/{id}/items/{itemId}/hsn {hsn}`:
  - allowed on accepted quotes for `billing:manage` or `quotes:approve`;
  - changes no money;
  - is audited as `quote.hsn_corrected` with old and new values, and adds an event.
- Change the finance error text to point there.
- Reopening a deal whose accepted quote has **no invoice**:
  - sets that quote to `cancelled`, with `cancel_reason = "deal reopened"` and an event;
  - this frees the partial unique index.
- If an **invoice exists**, reopen is refused with `quote_invoiced`: "Raise a credit note on INV-… first". The deal reopen path calls `quotes.on_deal_reopened(db, deal)`.
- `validUntil >= today (IST)` on create, revise and send. Accept is refused when `valid_until < today`, with `quote_expired`: "Revise to extend validity."

**Data:** add `cancelled` to `ck_crm_quotes_status`, plus `cancel_reason text`.

**Tests**
- Accept without HSN gives 422, then the HSN fix and the invoice work.
- Reopen with no invoice gives a cancelled quote and a new quote can be accepted.
- Reopen with an invoice gives 409.
- Past-validity accept gives 409.

**Acceptance (browser)**
- On a deal with one line lacking HSN, "Accepted" shows "Line 1 needs an HSN/SAC code" and is disabled.
- After the fix, "Raise invoice" produces an INV with the same total to the paisa.

#### P0-2 GST correctness and the current slab set

**Rates**
- Rates become `Numeric(5,2)` everywhere:
  - `crm_products.tax_pct`;
  - `crm_deal_items.gst_rate`, migrated Integer → Numeric;
  - `crm_quote_items.tax_pct`;
  - `finance_invoice_lines.gst_rate`.
- Allowed set lives in one place, `core/gst_rates.py`: `{0, 0.1, 0.25, 1.5, 3, 5, 6, 12, 18, 28, 40}`.
- 12 and 28 stay valid for legacy and special items, but the product form shows "5 / 18 / 40 (since 22 Sep 2025)" first and flags 12/28 with "check the current rate".
- One TS constant is generated from an API `GET /v1/gst/rates`, so there is no hand-copied list.

**Equal halves**
- Per line: `cgst = round(taxable × rate/2 / 100)`, `sgst = cgst`.
- IGST per line = `round(taxable × rate / 100)`.
- Totals are sums of line figures.
- Stored per line (`taxable_paise`, `cgst_paise`, `sgst_paise`, `igst_paise`) so the document's rate-wise summary is a `GROUP BY`, not a recompute.
- Existing quotes and invoices keep their stored totals. Only new documents use the new rule. Add a data note to `docs/decisions.md`.

**Supply type** `supply_type`: `b2b | b2c | sez_with_tax | sez_lut | export_with_tax | export_lut | deemed_export`.
- SEZ and export always use IGST, or 0 under LUT with the mandatory line "Supply meant for export/SEZ under LUT without payment of IGST".
- Derived default: b2b if the buyer has a GSTIN, else b2c. The person may override.

**Place of supply** is stored on the quote as `pos_state_code char(2)`, from the buyer GSTIN, else the shipping state, else the buyer state. It is shown as "Maharashtra (27)".

**Revise** recomputes `same_state` and POS from current data every time.

**Tests** (table-driven, ≥15 cases): odd paisa gives equal halves, 40 % slab, 0.25 % line, LUT gives zero tax with the legend, mixed rates give the per-rate summary, and quote figures equal invoice figures for every case.

**Acceptance:** a ₹100.01 line at 18 % intra-state shows CGST ₹9.00 and SGST ₹9.00 (not 9.00/9.01). A 40 % product can be created and quoted.

#### P0-3 Quote builder on the quote, not only on the deal

**User story:** "As a rep I adjust lines, terms and validity on the quote itself, and the deal value follows the accepted quote."

**Data**

`crm_quote_items` is rebuilt:
- `tenant_id` and composite FK `(tenant_id, quote_id)`, so RLS uses `tenant_id` directly;
- `position int`, `product_id`, `description varchar(500)`, `details text`, `hsn varchar(8)`, `unit varchar(10)` (UQC: NOS, KGS, HRS, …);
- `quantity numeric(12,3)`, `unit_price_paise bigint`;
- `discount_kind ('pct'|'amount')`, `discount_value numeric(12,2)`;
- `gst_rate numeric(5,2)`;
- `taxable_paise`, `cgst_paise`, `sgst_paise`, `igst_paise` (bigint);
- `kind ('item'|'charge')` for freight or packing. A charge takes the highest line rate by default (composite supply) and can be overridden.

`crm_quotes` adds:
- `title`, `issued_on date`, `owner_id`, `supply_type`, `pos_state_code`;
- `bill_to jsonb`, `ship_to jsonb` (name, address, city, state, pin, gstin, copied from the account or contact at creation and editable);
- `quote_discount_paise` (applied pro rata to item lines **before tax**, shown as its own line), `round_off_paise` (±50 max, setting on/off);
- `taxable_paise`, `cgst_paise`, `sgst_paise`, `igst_paise`, `total_paise` (migrate from Numeric; keep the old columns one release, then drop);
- `terms text`, `payment_terms`, `delivery_terms`;
- `approval_state`, `max_line_discount_pct` and `blended_discount_pct` (computed);
- `public_token_hash`, `first_viewed_at`, `last_viewed_at`, `view_count`.

**Behaviour**
- Create still starts from the deal's items. The quote's own lines are then editable while it is `draft`.
- On accept, deal items are replaced from the accepted quote's lines and the deal amount = quote taxable. This keeps the "deal value = what was sold" rule and makes accept the single writer.
- "Refresh from deal pricing" button for drafts.

**API**
- `PUT /v1/quotes/{id}` (draft only, with `version` for optimistic locking): header and lines in one call, returning the computed totals.
- `POST /v1/quotes/{id}/duplicate`.
- `GET /v1/quotes/{id}` gains `allowedActions` and `events`.

**UI (builder)** at `/quotes/{id}`:
- Two-column on desktop: lines editor on the left, a sticky "Summary" panel on the right with taxable, discount, rate-wise CGST/SGST or IGST, round-off and total, plus GST basis text ("Within Maharashtra: CGST + SGST").
- On phone, lines become stacked cards ("Website build · 1 × ₹50,000 · 18 % · SAC 998314") with an edit sheet. The summary is a bottom bar with the total that expands. There is a sticky "Send" primary button.
- Product picker searches the catalogue and fills HSN, unit, rate and GST. A custom line is allowed.

**States**
- Loading skeleton.
- Read-only banner when not draft: "Sent 12 Nov – revise to change".
- Validation inline per line: HSN missing, quantity ≤ 0, discount above allowed shows "needs approval".
- Server error toast, with the field highlighted from `error.field`.

**Tests:** PUT on sent gives 409; optimistic lock conflict gives 409; quote discount pro rata gives the same totals as the equivalent line discounts; accept rewrites deal items with history.

#### P0-4 Frozen, branded document and real PDF

**Data**
- A `crm_quote_versions` row is written at **every send**, not only at revise. Its snapshot holds the full document model:
  - seller: legal name, address, GSTIN, PAN, state code, email, phone, logo blob id;
  - buyer: bill-to, ship-to, GSTIN, POS;
  - lines, rate-wise summary, totals, terms;
  - bank/UPI details if recorded;
  - signatory name and designation.
- Plus `pdf_blob_key`, `sha256`, `issued_on`, `sent_by`.
- Revise creates the next number, and the previous sent version stays retrievable.

**Rendering:** one server template, `crm/templates/quote.html` (Jinja). It is used:
1. by `GET /v1/quotes/{id}/document.html?version=N` (in-app viewer iframe and public page);
2. by the worker, to produce the PDF with **WeasyPrint**.
   - Add `weasyprint` and Pango plus Noto Sans/Noto Sans Devanagari fonts (₹ glyph) to `backend/Dockerfile`.
   - Chosen over headless Chromium because it is small, needs no auth hop, and is deterministic.
   - `GET /v1/quotes/{id}/pdf?version=N` streams it as `Q-0007-R2.pdf`.

**Document content (in this order)**
1. Logo, "QUOTATION", number + revision, issue date (`issued_on`, never `updated_at`), valid until, POS with code.
2. From and To / Ship to blocks.
3. Lines: # / description + details / HSN-SAC / qty + UQC / rate / discount / taxable / GST %.
4. Rate-wise tax summary.
5. Total in figures and words.
6. Terms.
7. Bank/UPI, shown only if recorded.
8. "For <Company> – Authorised Signatory" with name. An image signature is allowed in P1.
9. Footer: "This is a quotation, not a tax invoice", page X of Y, document hash short id.

**Settings** `crm_quote_settings` (one row per tenant):
- `prefix` (default `QT`), `fy_series bool` (gives `QT/25-26/0007`);
- `default_validity_days` (15);
- `default_terms` and `default_payment_terms`;
- `show_bank bool`, `bank_account_ref` (a reference to a Finance receiving account if one exists; otherwise fields here, with the account number shown masked in the UI and full only on the document);
- `signatory_name`, `signatory_title`, `round_off bool`.
- Page: Settings → Sales → Quotes, editable by `quotes:settings` (owner and admin by default).

**Numbering** moves to `crm_quote_series(tenant_id, fy, next_value)` under the existing advisory lock. Existing `Q-000n` numbers are kept.

**Tests**
- Golden HTML snapshot.
- PDF bytes non-empty and `sha256` stored.
- Changing the company address after sending does not change version N's document.
- Date equals `issued_on` after a status change.

**Acceptance**
- Print view and PDF match.
- At 375 px the in-app viewer scales the A4 page to fit and has a "Download PDF" button, with no horizontal scroll.

#### P0-5 Send from Janus (email and WhatsApp) with delivery state

**User story:** "As a rep I press Send, pick email or WhatsApp, see the message, and it goes from our own mailbox or number. The deal timeline shows sent, delivered and read."

**Flow:** `POST /v1/quotes/{id}/send {channel: 'email'|'whatsapp'|'manual', numberId?, mailboxId?, to?, message?, templateName?, parameters?}`.
1. Check `allowedActions` includes `send`: approval satisfied (P0-6), HSN rule, validity ≥ today.
2. Freeze the version (P0-4), render the PDF synchronously, ≤ 3 s or the job fallback below.
3. Mint the public token (P0-7).
4. Queue the message **through the existing chat queue**, so it lands in the customer's chat thread:
   - **email:** `whatsapp/service.py:queue_message` with the email provider. The PDF goes as an attachment (`providers/email.py:254` already adds attachments). The body comes from a template with `{{quote.link}}`. Respect `do_not_contact`.
   - **WhatsApp inside the 24 h window:** upload the PDF as outbound `ChatMedia` and send `kind=document` with a caption containing the link.
   - **WhatsApp outside the window:** needs an approved **utility** template with a DOCUMENT header and `{{1}}` = quote number, plus a URL button = link. Needs `whatsapp_opt_in` (`service.py:676-681`). If none is approved, the dialog says so and offers "Copy link" or wa.me.
   - **manual:** status becomes sent, records "sent outside Janus", and offers "Copy link" plus "Open WhatsApp" (`https://wa.me/<e164>?text=` with the prefilled text and link; the phone number comes from the record, never the URL query of a Janus page).
5. Set status to `sent` with `sent_at`, `sent_channel` and `message_id`. Write a `crm_quote_events` row.

Delivered and read come from existing WhatsApp status webhooks and email sends, mapped by `message_id` to `quote.delivered` / `quote.read` events.

**Data:** `crm_quote_events(id, tenant_id, quote_id, version, kind, channel, message_id, actor_user_id, actor_label, ip, user_agent, details jsonb, at)`.
- Append-only: RLS, plus a trigger refusing UPDATE and DELETE.
- Kinds: created, edited, approval_requested, approved, approval_rejected, sent, delivered, read, viewed, accepted, declined, expired, reminder_sent, revised, cancelled, invoiced, hsn_corrected.

**Worker:** a `quote_render` job in the `business` lane, for PDFs over the time budget and for re-renders. If rendering fails, the send fails visibly as "PDF could not be made, try again" and the quote stays draft.

**UI:** send dialog (sheet on phone).
- Channel tabs show only connected channels (`GET /v1/whatsapp/numbers`), with recipient prefilled from the contact.
- Editable message preview, attachment chip `QT-25-26-0007.pdf`, link preview.
- Consent warnings inline ("No WhatsApp opt-in recorded: only a template can be sent after they write to you").
- Empty state when there are no channels: "Connect email or WhatsApp in Customer chats → Numbers", with Copy link available.

**Automation:** emit `quote_sent` (P1 adds the rest).

**Tests**
- Email send queues one outbound message with the PDF attachment.
- WhatsApp inside the window queues a document; outside it, no template gives 422 `template_required`.
- `do_not_contact` gives 409.
- Rep cannot send another rep's quote (404).
- Event rows are written.

**Acceptance (QA kit, email printed not sent)**
- Send by email puts an entry in the stack log with the attachment and link.
- The chat thread shows the outbound message.
- The deal timeline shows "Quote QT/25-26/0007 sent by email".

#### P0-6 Discount approval

**User story:** "As a sales head I set: up to 10 % any rep; 10–20 % needs the rep's manager; above 20 % needs a director. Nothing above the limit can be sent or accepted without approval."

**Data**
- `crm_discount_rules(tenant_id, id, min_pct, max_pct, approver ('manager'|'role'|'user'), approver_role, approver_user_id, measure ('line_max'|'blended'), active)`.
- Defaults: none, so behaviour is unchanged until configured. The settings page suggests 10 % / 20 %.
- On quotes: `approval_state ('not_needed'|'pending'|'approved'|'rejected')`, `approval_for_hash` (hash of lines + discount, so editing after approval resets it), `approved_by`, `approved_at`, `approval_note`.

**Measure**
- Line max discount = the highest of line discount % and quote discount as % of gross.
- Blended = 1 − taxable ÷ gross list value.
- Both are computed server-side on every PUT.

**Permission:** new `quotes:approve`, granted by default to owner, admin and manager roles (`org/service.py`). "manager" means the rep's reporting-line manager, from the existing team structure. If there is none, it falls back to any `quotes:approve` holder.

**API**
- `POST /quotes/{id}/request-approval {note}`.
- `POST /quotes/{id}/approve {note}`.
- `POST /quotes/{id}/reject-approval {reason}`.
- Approver cannot be the quote owner.
- `send` and `accept` are refused with `approval_needed` while pending or rejected.

**Notification:** a push and in-app notification to approvers, using the existing push lane, plus a "Waiting for my approval" filter on `/quotes`.

**Tests:** 15 % with the rule gives send 409; approval by the owner gives 403; approval by the manager lets send work; editing a line after approval sets state back to pending; an agent cannot change rules (403).

**Acceptance:** a rep sees "Needs approval from Priya (discount 15 % > 10 %)" and a "Request approval" button. Priya approves from her list on phone.

#### P0-7 Public view, accept and decline link with audit

**User story:** "As the customer I open the link on my phone, read the quotation, download the PDF, and tap Accept (typing my name) or Decline (with a reason). The seller is told at once."

**Token**
- 32 random bytes, base64url. Only the sha256 is stored (`public_token_hash`), the same pattern as `calls/service.py:25,252-265`.
- `SECURITY DEFINER` function `quote_token_tenant(hash)` mirrors `customer_call_tenant` (`0039_customer_calls.py:85-92`). The public handler then calls `set_context(tenant_id)` and all queries stay under RLS.
- The link is per quote, not per version. It always shows the **latest sent version**.
- The token is revoked on cancel and expires at valid_until + 30 days, with a view-only "expired" page after that.

**Backend:** `public = APIRouter(prefix="/v1/public/quotes")`.
- `GET /{token}`: company name and logo, document HTML for the latest sent version, status, validity, `canRespond`. Records a `viewed` event, deduped per IP + UA per 30 min, and updates `first_viewed_at`, `last_viewed_at` and `view_count`.
- `GET /{token}/pdf`.
- `POST /{token}/accept {name (2–120), email|phone optional, agree: true, version}`.
  - Refused if `version` ≠ latest sent (`quote_revised`: "This quote was updated; please review the new version"), if expired, or if already responded.
  - Stores `accepted_by_name`, `accepted_contact`, `acceptance_ip`, `acceptance_ua`, `accepted_version`, `accepted_doc_sha256` and `accepted_at`.
  - Then runs the same `accept` path as staff (wins the deal, rewrites deal items) with actor = system user and `actor_label = "Customer: <name>"`.
- `POST /{token}/decline {reason (3–500)}` sets status `rejected` with `decline_reason`.
- Rate limit: 30 GET / 5 POST per token per hour. Responses carry no internal ids.

**Proxy:** add `public\/quotes\/[A-Za-z0-9_-]{40,60}(\/(pdf|accept|decline))?` to `lib/api/routes/quotes.ts`.

**Frontend:** `app/q/[token]/page.tsx`, outside `(app)` and outside the session provider. No auth, `noindex`.
- Header: company logo and name, "Quotation QT/25-26/0007 · Valid until 15 Dec 2026", status pill.
- Body: the server document (scaled to width on phone).
- Sticky bottom bar on phone: total, plus [Decline] [Accept].
- Accept sheet: name field, "I accept this quotation and its terms" checkbox, Accept button.
- Decline sheet: reason chips (price, timing, chose another supplier, other) plus a text field.
- Result screens: "Accepted on 29 Nov 2026 by Ravi Kumar. <Company> has been told."; "Declined"; "Expired, contact <seller phone/email as recorded>"; "Revised" (it auto-shows the latest).
- Error states: invalid link (generic 404), network retry.

**Seller notifications:** push and in-app to the owner on viewed (first view only), accepted and declined. Deal timeline entries. Automation events `quote_viewed`, `quote_accepted`, `quote_declined`.

**Tests**
- Token not stored in clear.
- Another tenant's token gives 404.
- Accepting a stale version gives 409.
- Double accept gives 409.
- Accept wins the deal and writes events with IP and UA.
- Decline sets rejected.
- Views are deduped.
- Revoked on cancel.
- Rate limit returns 429.
- RLS: the public handler cannot read outside the token's tenant.

**Acceptance (browser, logged out, 375 px)**
- Open the link, tap Accept, type a name, confirm.
- In the app the quote shows "Accepted by Ravi Kumar via link · 29 Nov 14:05 · from 1.2.3.4", and the deal is Won.

#### P0-8 Expiry job

- Worker job `quote_expiry` in the `timers` lane (`worker/main.py:39-45`). It runs every 10 min and acts on sent quotes whose `valid_until < today (IST)`:
  - sets status `expired` with `expired_at`;
  - writes an event;
  - enqueues `quote_expired`;
  - notifies the owner.
- Idempotent, one transaction per tenant batch, using `SELECT … FOR UPDATE SKIP LOCKED`.
- **Test:** freeze time, run once, and check that only past-validity sent quotes expire and a second run changes nothing.

#### P0-9 List page fixes (`/quotes`)

- Exact money via `rupees()`.
- Search by number, customer, deal and owner (server-side `q=`).
- Filters: status, owner, "awaiting my approval", "viewed, not answered", "expiring in 7 days".
- Server pagination with `limit` and `cursor`, plus a total count.
- Stats from a server `GET /v1/quotes/summary`, counting the latest version per deal: open value, accepted value (this month), win rate, average days to accept.
- Row actions from `allowedActions`. Raise invoice and view invoice links.
- Formatted dates, and a "Viewed 3×" chip.
- Phone layout below `sm`:
  - cards: number + status, customer, total, valid-until or "viewed" line, and a ⋯ menu;
  - stats become a horizontal scroll strip of 4 cards;
  - filters go into a sheet.
- Empty states:
  - none yet: "Quotes are made from a deal" with an "Open deals" button;
  - filtered: "No quotes match" with a Clear filters button;
  - error: "Couldn't load quotes" with a Retry button.
- Nav item permission becomes `leads:read_own` (match the API).

**P0 tests to write in total**
- The P0-1…P0-8 tests above.
- The scope matrix: rep vs another rep for every quote endpoint, including public.
- Concurrent numbering.
- GST table.
- An e2e journey `.test/e2e/journeys/quote-to-cash.spec.ts`: deal, then items, then quote, then approval, then send email, then public accept (separate context), then deal won, then invoice, then the totals match.

---

### P1: what a sales team expects next

1. **Reminders.**
   - Settings: on or off, days before expiry (default 3), and "no view after N days" (default 2).
   - Job `quote_reminders` (timers lane) sends through the same channel as the original. WhatsApp outside 24 h only via an approved template; email always allowed unless `do_not_contact`.
   - Max 2 reminders per version. Writes a `reminder_sent` event.
   - The quote has a per-quote "Pause reminders" switch.
   - (Refrens sends automatic reminders only when valid-till is set; same rule here.)
2. **Automation triggers and steps.**
   - Triggers: `quote_sent`, `quote_viewed`, `quote_accepted`, `quote_declined`, `quote_expired`, `quote_approval_requested`.
   - `TRIGGER_RECORD["quote_*"] = "quote"`, `ALSO_GIVES = {"deal","lead"}`. Tokens `{{quote.number}}`, `{{quote.total}}`, `{{quote.link}}`, `{{quote.valid_until}}`.
   - Built-in rule toggles (backlog CP-10): quote sent moves the deal to the "Proposal" stage; quote declined creates a follow-up activity for the owner.
3. **Line diff between versions.** "v2 vs v1: +1 line, Hosting ₹12,000 → ₹10,000, total −₹2,360." Shown in version history, also in the deal tab.
4. **Quote templates.** Saved line bundles and terms per product line or workspace ("AMC – Standard"). New quote from template.
5. **Email OTP on acceptance** for quotes above a configurable value (default ₹5 lakh). The OTP goes to the email or phone on record, not one the customer types. Stores `verified_via`.
6. **Countersign / internal sign-off image.** Upload a signature image for the signatory (blob store), printed on the document.
7. **Advance payment on accept.**
   - Show recorded UPI ID or QR, and bank details, on the public page and the PDF.
   - "Mark advance received" records a Finance payment against the invoice when raised.
   - A payment gateway link is P2.
8. **Proforma invoice.** "Make proforma" from an accepted quote, as a non-tax document with its own `PI/` series. It reuses the template with the title "Proforma Invoice". Common in Indian B2B for advances. (Per `qa-kit/memory/research/crm-sales.md:54`, a proforma is not a GST document.)
9. **HSN/SAC search master** (backlog CO-4): a CBIC HSN/SAC list shipped as seed data, searchable in the product form and line editor, suggesting the rate.
10. **Customer-side "request changes"**: a third button on the public page with a comment, giving event `change_requested` and a notification. The quote stays sent.
11. **Quote analytics:** time to first view, view-to-accept rate, discount given vs win rate per rep. Lives on `/quotes/summary`.
12. **Multi-currency for exports:** `currency` + `fx_rate` on the quote, with GST computed in INR. Show both on the document.

### P2: enterprise and differentiators

1. **Legal e-sign** via Aadhaar eSign / DSC provider (Refrens and Zoho Sign style), stored as signed PDF plus certificate.
2. **Payment link on accept** (Razorpay or Cashfree payment link for the advance %). On webhook, record the payment and auto-raise the invoice. HubSpot-style "paid quote never expires".
3. **Sales order step** between quote and invoice, for goods businesses with partial delivery and progress invoicing. Links to `operations/dispatches`.
4. **Price books and tiered pricing** per account segment. Product bundles with optional lines the customer can tick on the public page (optional items).
5. **AI assist:** draft the cover message, summarise the customer's chat into quote terms, and warn "discount 18 % is above this rep's 90-day median 6 %". The model gets the chat as quoted data (the same guard as `whatsapp/assist.py:25`).
6. **E-invoice handoff:** when Finance turns on IRN, the quote's buyer GSTIN, POS and HSN flow straight in. This requires the Finance gap from §1.3 (buyer GSTIN/POS on `InvoiceCreate`) to be closed.
7. **Multi-entity quoting** from the right legal entity (Portfolio companies) with its own GSTIN and series.

---

### Permissions summary (final)

| Action | Who |
|---|---|
| View quote | CRM scope on the deal (`leads:read_own` / `read_team` / `read_all`) |
| Create, edit draft, send, revise, mark accepted/declined manually | `leads:write` + scope. Manual accept needs a "how they accepted" note (WhatsApp, email, phone, signed copy upload) stored on the event. |
| Approve discount | `quotes:approve`, reporting-line manager first. Never the owner. |
| Quote settings, discount rules, numbering | `quotes:settings` (owner and admin) |
| Fix HSN on accepted quote | `billing:manage` or `quotes:approve` |
| Raise invoice | `billing:manage` |
| Customer public actions | holder of the token, latest sent version only |

### Worker jobs summary

| Job | Lane | Cadence | Idempotency |
|---|---|---|---|
| `quote_render` | business | on demand | keyed by (quote, version) and sha256 |
| `quote_expiry` | timers | 10 min | status guard + SKIP LOCKED |
| `quote_reminders` (P1) | timers | 15 min | unique (quote, version, reminder_no) |
| approval notifications | push | on event | event id |

### Migration order (no rework)

1. `0137_quote_lines_paise`: tenant_id on items, paise columns, per-line tax columns, numeric GST rates (quotes, deal items, products, invoice lines), `supply_type`, `pos_state_code`, `issued_on`, `bill_to`/`ship_to`, `cancelled` status.
2. `0138_quote_events_settings_series`: events (append-only trigger), settings, series, discount rules, approval columns, `quotes:approve` and `quotes:settings` grants on default roles.
3. `0139_quote_public_link`: token hash, view columns, the `quote_token_tenant()` SECURITY DEFINER function, acceptance evidence columns.
4. After one release: drop the Numeric rupee columns on `crm_quotes` and `crm_quote_items`.

### Browser-checkable acceptance criteria (P0 done means all pass)

1. A deal with 2 products (one SAC 998314 at 18 %, one HSN 8471 at 18 %), customer GSTIN 29… and seller 27…: the quote shows IGST, and POS reads "Karnataka (29)".
2. Changing the customer GSTIN to 27… and revising shows CGST = SGST, equal to the paisa.
3. A line discount of 15 % with a 10 % rule: Send is disabled with "Needs approval". After the manager approves on phone, Send is enabled.
4. Send by email: the QA stack log shows the mail with `QT-25-26-0001.pdf` attached and a `/q/…` link. The chat thread shows it.
5. The `/q/…` link in a logged-out phone-sized browser shows the document. Accept with a name: the app shows "Accepted by <name> via link" with time and IP, and the deal is Won at the taxable value.
6. Changing the company address in Portfolio does not change the sent PDF, which has the same sha256.
7. Raise invoice: the INV total equals the quote total to the paisa, and the quote shows "Invoiced as INV-…" with a link.
8. Reopening that deal is refused ("credit-note INV-… first"). On a deal without an invoice, reopen cancels the quote and a new quote can be accepted.
9. A sent quote with yesterday's validity becomes Expired within 10 minutes without anyone touching it. Its public link shows "Expired".
10. `/quotes` at 375 px shows cards, no horizontal scroll, and exact rupee amounts. Search by customer name finds the quote.
