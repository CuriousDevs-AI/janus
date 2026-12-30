import { attentionOf, femaAge, outsideSales, payrollFor, RATE_MINIMUM, winRate, winRateText } from "@/features/portfolio/lib/companies";
import { businessName, sells } from "@/features/portfolio/lib/business";
import { day, dealMoney, inr, todayIst } from "@/features/portfolio/lib/format";
import { isAdviceQuestion } from "@/features/portfolio/lib/advisor";

/** "Kavita Stores'" and "Neema Textiles'", "Asha's". */
const whose = (name: string) => name.endsWith("s") ? `${name}'` : `${name}'s`;
const healthWord = { red: "Needs you", amber: "Watch", green: "On track" } as const;
import type { FunnelStep, PortfolioCompany, PortfolioKnowledgeItem, PortfolioPeriod } from "@/features/portfolio/types";

/** matched: false when no rule fits; knowledge: true when the answer quotes what the owner told Janus. */
export type Answer = { text: string; rows?: [string, string][]; matched?: false; knowledge?: true };

const MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];
const MONTH = new RegExp(`\\b(${MONTHS.map((month) => month === "may" ? "may(?=\\s+\\d{4})" : `${month}|${month.slice(0, 3)}`).join("|")}|sept)\\b\\.?(?:\\s+(\\d{4}))?`);

/** The month a question names, as "2026-12"; without a year, the latest one that has begun. */
export function monthAsked(q: string, today = todayIst()): string | null {
  const found = MONTH.exec(q);
  if (!found) return null;
  const month = MONTHS.findIndex((name) => name.startsWith(found[1].slice(0, 3))) + 1;
  const [year, now] = today.split("-").map(Number);
  return `${found[2] ?? (month > now ? year - 1 : year)}-${String(month).padStart(2, "0")}`;
}

/** The period a question names when the page is on another one, in the asker's words; null when they agree or none is named. */
export function otherPeriod(q: string, period?: PortfolioPeriod): string | null {
  if (!period) return null;
  const month = monthAsked(q);
  if (month) return period.key === "month" && period.start.startsWith(month) ? null : MONTH.exec(q)![0];
  const named: [PortfolioPeriod["key"], RegExp][] = [
    ["fy", /\b(this|current) (financial |fiscal )?year\b|\bfinancial year\b|\bfiscal year\b|\bfy\b|\byear to date\b|\b(is|iss) saal\b/],
    ["quarter", /\b(this|current) quarter\b/],
    ["month", /\b(this|current) month\b|\b(is|iss) mahine\b/],
  ];
  for (const [key, words] of named) {
    const found = words.exec(q);
    if (found) return key === period.key ? null : found[0];
  }
  return null;
}

/** Figures worked out for the period on the page; what is owed or waiting is as of today instead. */
const BY_PERIOD = /\b(sales?|sold|revenue|turnover|income|profits?|margin|loss(es)?|losing|costs?|spen[dt]|collect\w*|received|customers?|clients?|leads?|won|conversion|win rate|perform\w*|bikri)\b/;

/**
 * Answers from the figures on the page only, naming the company and the number, and says when it cannot.
 * A question about another period than the page's is told which period its figures are for.
 */
export function answerLive(question: string, list: PortfolioCompany[], period?: PortfolioPeriod): Answer {
  const answer = answerFrom(question, list, period);
  const q = question.toLowerCase();
  const other = otherPeriod(q, period);
  if (!other || answer.matched === false || !BY_PERIOD.test(q) || /forecast sales|"[^"]+"\. Switch the period/.test(answer.text)) return answer;
  return { ...answer, text: `These figures are for ${period!.label}, not "${other}": switch the period above to see that. ${answer.text}` };
}

function answerFrom(question: string, list: PortfolioCompany[], period?: PortfolioPeriod): Answer {
  const q = question.toLowerCase();
  // A company by its full name, or by its first word when no other company shares it ("Neema" alone
  // cannot tell Neema Textiles from Neema Retail).
  const first = (item: PortfolioCompany) => item.name.split(" ")[0].toLowerCase();
  // With one company open (Business Management), every answer is about it by name.
  const named = (list.length === 1 ? list[0] : undefined) ?? list.find((item) => q.includes(item.name.toLowerCase())) ?? list.find((item) => new RegExp(`\\b${first(item).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`).test(q) && list.filter((other) => first(other) === first(item)).length === 1);
  if (!named && list.length > 1) {
    const ambiguous = list.filter((item) => new RegExp(`\\b${first(item).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`).test(q));
    if (ambiguous.length > 1) {
      const names = ambiguous.map((item) => item.name).join(", ");
      return { text: `That name matches more than one company: ${names}. Use the full name so I know which one you mean.` };
    }
  }
  const scope = named ? [named] : list;
  // A question with two asks ("how much do customers owe, and how much GST did we charge") gets
  // both answers, not only the first rule that matches. If either ask has no rule, it is read whole.
  const asks = q.split(/,?\s+and\s+(?=(?:how|what|which|who|when|where|why|is|are|do|does|did)\b)/);
  if (asks.length > 1) {
    // Two asks the same rule answers ("what do they owe and what is overdue") read as one answer.
    const answers = asks.map((ask) => answerFrom(ask, scope, period)).filter((answer, index, all) => all.findIndex((other) => other.text === answer.text) === index);
    if (answers.every((answer) => answer.matched !== false)) return { text: answers.map((answer) => answer.text).join(" "), rows: answers.flatMap((answer) => answer.rows ?? []) };
  }
  const top = <T,>(pick: (item: PortfolioCompany) => T | null | undefined, value: (item: PortfolioCompany) => number) => [...scope].filter((item) => pick(item) !== null && pick(item) !== undefined).sort((a, b) => value(b) - value(a))[0];
  const one = list.length === 1;
  if (/^\s*(hi|hello|hey|namaste|good (morning|afternoon|evening))\b[\s!.?]*$/.test(q)) {
    return { text: `Hello. Ask me about ${named ? named.name : "your companies"} in plain words, for example: what needs my attention, how is my sales team doing, what is our conversion this month, or how much do customers owe.` };
  }
  // Handing out leads is a change too, and "unassigned" must not read it as a question about owners.
  if (/^\s*(please\s+)?(assign|re-?assign|distribute|allocate|hand out|share out)\b/.test(q) || /^\s*(please\s+)?give\b.*\bleads?\b.*\bto\b/.test(q) || /\bround[\s-]?robin\b/.test(q)) {
    return { text: "I can't assign leads from here, and Janus can't hand out leads in bulk (round-robin or many at once) yet. In CRM & Sales, Leads, pick the leads and assign them together. A manager can also ask Janus Intelligence in CRM & Sales to give one lead to someone, and approve it there." };
  }
  // Charts and files are not something these answers make: say so before "sales" matches a figure.
  const gap = notYet(q);
  if (gap) return gap;
  // Janus reads records; it never changes them. Say so before "invoices" matches a figure or a fact.
  if (/^\s*(please\s+)?(delete|remove|erase|wipe|cancel|void|edit|change|update|create|add|send|pay|approve|reject|mark|close)\b/.test(q)) {
    return { text: "I only read your records; I cannot change, send or delete anything. Do it in the workspace it belongs to, where it is checked and asked for approval where needed." };
  }
  // Markets and other businesses are not in the records: say so instead of matching "stock" to inventory.
  if (/\b(share|stock) (price|market)|\bstock exchange\b|\bsensex\b|\bnifty\b|\bnasdaq\b|\b[a-z]+ inc\b/.test(q)) {
    return { text: `That is not in ${named ? `${named.name}'s` : "your companies'"} records. I answer only from what your companies record, not from markets or other businesses.` };
  }
  // Advice comes from the Advisor, which reads one company at a time.
  if (isAdviceQuestion(q)) return { text: `I advise on one company at a time. Open ${named ? named.name : "a company"} in Business Management and choose AI Assistant, Advisor: it lists what to fix first, why, and a plan I check against your figures.` };
  // Janus does not forecast: say so before anything else can match "sales" or "pipeline".
  const month = monthAsked(q);
  if (/forecast|predict|next (month|quarter|year)|will (we|it|sales|revenue)|\bwill\b.*\b(sales|revenue|turnover|profit|income)\b|going to (sell|make|earn)/.test(q) || (month !== null && month > todayIst().slice(0, 7) && /sales|revenue|turnover|profit|income/.test(q))) {
    // Deal value hidden for this person's CRM role: those deals are counted, not valued.
    const valued = scope.filter((item) => !item.dealValueHidden);
    const open = valued.reduce((sum, item) => sum + Number(item.crm.pipelineValue), 0);
    const deals = scope.reduce((sum, item) => sum + item.crm.openDeals, 0);
    const worth = valued.length === scope.length ? `${inr(open)} open in ` : valued.length ? `${inr(open)} open (value hidden for your role in ${scope.length - valued.length} ${scope.length - valued.length === 1 ? "company" : "companies"}) in ` : "deal value is hidden for your role; ";
    return { text: `I do not forecast sales, and I will not guess. What exists today: ${worth}${deals} open deal${deals === 1 ? "" : "s"}${named ? ` at ${named.name}` : ""}, which may or may not close.` };
  }
  // A period the figures do not cover is said out loud, not quietly swapped for another.
  const asked = /last (month|quarter|year)|previous (month|quarter|year)/.exec(q)?.[0];
  const unsupported = asked ? `I only have ${period?.label ?? "the period chosen above"} and the same days before it, not "${asked}". Switch the period above for more. ` : "";
  // Who owns the leads: the sales team, and leads nobody is answerable for.
  const ownerQuestion = /\b(no owner|unassigned|not assigned|nobody owns|without an owner)\b/.test(q);
  const teamQuestion = /\b(sales ?team|salespeople|sales people|reps?|representatives?|who (has|owns|got|brought|won) (the )?most|each (person|owner)|by (person|owner))\b/.test(q);
  if (ownerQuestion || teamQuestion) {
    const reps = scope.flatMap((item) => (item.reps ?? []).map((rep) => ({ ...rep, company: item.name, hidden: Boolean(item.dealValueHidden) })));
    if (!scope.some((item) => item.reps)) return { text: "Who owns each lead is not in these figures yet. Open CRM & Sales, Leads, to see each lead's owner." };
    const unowned = reps.filter((rep) => !rep.assigned);
    const open = unowned.reduce((sum, rep) => sum + rep.openLeads, 0);
    if (ownerQuestion) {
      return { text: open ? `${open} open lead${open === 1 ? " has" : "s have"} no owner${named ? ` at ${named.name}` : ""}, so nobody is answerable for following ${open === 1 ? "it" : "them"} up. Assign ${open === 1 ? "it" : "them"} in CRM & Sales, Leads.` : `Every open lead${named ? ` at ${named.name}` : ""} has an owner.`, rows: unowned.map((rep) => [rep.company, `${rep.openLeads} open · ${rep.leads} came in this period`]) };
    }
    const owners = reps.filter((rep) => rep.assigned).sort((a, b) => Number(b.wonValue) - Number(a.wonValue) || b.leads - a.leads);
    if (!owners.length) return { text: open ? `No lead has an owner yet: all ${open} open lead${open === 1 ? " is" : "s are"} unassigned. Assign them in CRM & Sales, Leads.` : "No leads came in or were won this period, and none are open." };
    const rows = reps.map((rep): [string, string] => [rep.assigned ? rep.name : "Nobody yet", `${rep.leads} new · ${rep.won} won${rep.won && !rep.hidden ? ` (${inr(Number(rep.wonValue))})` : ""} · ${rep.openLeads} open now${scope.length > 1 ? ` · ${rep.company}` : ""}`]);
    if (owners.length === 1) {
      const only = owners[0];
      return { text: unsupported + `Only ${only.name} owns leads: ${only.leads} new this period, ${only.won} won${only.won && !only.hidden ? ` (${inr(Number(only.wonValue))})` : ""} and ${only.openLeads} open now.${open ? ` ${open} open lead${open === 1 ? " has" : "s have"} no owner.` : ""}`, rows };
    }
    const most = [...owners].sort((a, b) => b.leads - a.leads)[0];
    const lead = owners[0];
    return {
      text: unsupported + `${most.name} has the most new leads this period (${most.leads}).${lead.hidden ? ` Deal value is hidden for your role, so nobody is ranked by what they won.` : Number(lead.wonValue) > 0 ? ` ${lead.name} won the most: ${inr(Number(lead.wonValue))} from ${lead.won} deal${lead.won === 1 ? "" : "s"}.` : " Nobody has won a deal yet this period."}${open ? ` ${open} open lead${open === 1 ? " has" : "s have"} no owner.` : ""}`,
      rows,
    };
  }
  // The day's calls: open calls, meetings and tasks due today and those whose day has passed, plus
  // leads past their follow-up date with no task. The server counts them as CRM does (one definition).
  if (/follow.?ups?\b|call today|who (should|do|must) (i|we) call|calls? (are )?due/.test(q)) {
    const today = scope.reduce((sum, item) => sum + (item.crm.followUpsToday ?? 0), 0);
    const overdue = scope.reduce((sum, item) => sum + (item.crm.followUpsOverdue ?? 0), 0);
    const rows = scope.flatMap((item) => (item.crm.followUpList ?? []).map((lead): [string, string] => [lead.name, `${lead.on < todayIst() ? `overdue since ${day(lead.on)}` : "due today"}${scope.length > 1 ? ` · ${item.name}` : ""}`]));
    if (!today && !overdue) return { text: `No follow-up is due${named ? ` at ${named.name}` : ""} today, and none is overdue.` };
    const parts = [overdue ? `${overdue} follow-up${overdue === 1 ? " is" : "s are"} overdue` : "", today ? `${today} ${today === 1 ? "is" : "are"} due today` : ""].filter(Boolean);
    return { text: `${parts.join(" and ")}${!today ? "; none is due today" : !overdue ? ", none overdue" : ""}${rows.length < today + overdue ? `. The earliest ${rows.length}` : ""}. Mark each one done in CRM & Sales, Activities, and set the next date.`, rows };
  }
  // What each department asks most: answered before the broader rules below can take the words.
  if (/\bleads?\b/.test(q) && /attention|need|follow|quiet|stale|chase|call|untouched|waiting|pending|stuck|ignored|forgot/.test(q)) {
    const quiet = scope.reduce((sum, item) => sum + (item.crm.quietLeads ?? 0), 0);
    const rows = scope.flatMap((item) => (item.crm.quietList ?? []).map((lead): [string, string] => [lead.name + (lead.company ? `, ${lead.company}` : ""), `${lead.stage.replaceAll("_", " ")} · no activity for ${lead.days} day${lead.days === 1 ? "" : "s"}${scope.length > 1 ? ` · ${item.name}` : ""}`]));
    if (!quiet) return { text: `No open lead has gone quiet${named ? ` at ${named.name}` : ""}: every one has had a call, message or move in the last 3 days.` };
    return { text: `${quiet} open lead${quiet === 1 ? " has" : "s have"} had no call, message or move for 3 days or more${rows.length < quiet ? `. The ${rows.length} waiting longest` : ""}. Follow them up from CRM & Sales, Leads.`, rows };
  }
  if (/\b(tickets?|support|escalat\w*|complaints?)\b/.test(q)) {
    const rows = scope.filter((item) => item.support).map((item): [string, string] => [item.name, `${item.support!.open} open · ${item.support!.urgent} urgent · ${item.support!.escalated} escalated · ${item.support!.olderThanWeek} open more than a week`]);
    if (!rows.length) return { text: "Support tickets are not shared with your role." };
    const open = scope.reduce((sum, item) => sum + (item.support?.open ?? 0), 0), old = scope.reduce((sum, item) => sum + (item.support?.olderThanWeek ?? 0), 0);
    return { text: open ? `${open} ticket${open === 1 ? " is" : "s are"} open${old ? `, ${old} of them for more than a week` : ""}.` : "No support ticket is open.", rows };
  }
  if (/\b(on leave|leave|absent|time off|holiday)\b/.test(q)) {
    const rows = scope.filter((item) => item.people).map((item): [string, string] => [item.name, `${item.people!.onLeaveToday} on leave today · ${item.people!.pendingLeave} leave request${item.people!.pendingLeave === 1 ? "" : "s"} waiting for approval`]);
    if (!rows.length) return { text: "Leave is not shared with your role." };
    const away = scope.reduce((sum, item) => sum + (item.people?.onLeaveToday ?? 0), 0), waiting = scope.reduce((sum, item) => sum + (item.people?.pendingLeave ?? 0), 0);
    return { text: `${away ? `${away} ${away === 1 ? "person is" : "people are"} on leave today` : "Nobody is on leave today"}; ${waiting ? `${waiting} leave request${waiting === 1 ? " waits" : "s wait"} for a decision, in HR's Leave.` : "no leave request is waiting."}`, rows };
  }
  if (/\b(claims?|reimburs\w*)\b/.test(q)) {
    const rows = scope.filter((item) => item.people).map((item): [string, string] => [item.name, `${item.people!.pendingClaims} waiting${item.people!.pendingClaims && item.people!.claimsValue ? ` · ${inr(Number(item.people!.claimsValue))}` : ""}`]);
    if (!rows.length) return { text: "Claims are not shared with your role." };
    const waiting = scope.reduce((sum, item) => sum + (item.people?.pendingClaims ?? 0), 0);
    return { text: waiting ? `${waiting} expense claim${waiting === 1 ? " waits" : "s wait"} for a decision.` : "No expense claim is waiting.", rows };
  }
  if (/\b(suppliers?|vendors?|bills?|payables?|creditors?)\b/.test(q) && !/customer|\b(gst|tds)\b/.test(q)) {
    const rows = scope.filter((item) => item.money).map((item): [string, string] => [item.name, `${inr(Number(item.money!.payable))} owed to suppliers · ${inr(Number(item.money!.payableLate))} past due · ${inr(Number(item.money!.payableDueThisWeek))} more due within 7 days`]);
    if (!rows.length) return { text: "Money is not shared with your role." };
    const late = scope.reduce((sum, item) => sum + Number(item.money?.payableLate ?? 0), 0);
    return { text: `You owe suppliers ${inr(scope.reduce((sum, item) => sum + Number(item.money?.payable ?? 0), 0))}${late > 0 ? `, and ${inr(late)} of it is past its due date` : ""}.`, rows };
  }
  if (/\b(cash|bank balance|in the bank|runway)\b/.test(q)) {
    const known = scope.filter((item) => item.cash?.total != null);
    if (!known.length) return { text: scope.some((item) => item.money) ? "Janus has no bank statement for this, so it does not know the cash in the bank. Import one in Finance, under Bank." : "Money is not shared with your role." };
    return { text: `Cash in the bank: ${inr(known.reduce((sum, item) => sum + Number(item.cash!.total), 0))}, from the latest bank statements.`, rows: known.map((item): [string, string] => [item.name, `${inr(Number(item.cash!.total))} on ${day(item.cash!.asOf)}${item.cash!.runwayMonths != null ? ` · lasts about ${item.cash!.runwayMonths} months at the recent pace` : ""}`]) };
  }
  if (/\bgst\b/.test(q) && /\b(pay|payable|liabilit\w*|how much|owe)\b/.test(q) && !/\b(due|file|filing|return)\b/.test(q)) {
    const known = scope.filter((item) => item.gst);
    if (!known.length) return { text: "GST from the books is not set up, or not shared with your role. Add the GSTIN and choose monthly or quarterly returns in Compliance." };
    const { thisMonth, lastMonth } = known[0].gst!;
    const which = month === null || month === thisMonth.month.slice(0, 7) ? /\blast month\b|pichh?le mahine/.test(q) ? "lastMonth" : "thisMonth" : month === lastMonth.month.slice(0, 7) ? "lastMonth" : null;
    if (!which) return { matched: false, text: `I have GST for ${lastMonth.label} and ${thisMonth.label} only. Open Finance, GST Returns, for another month.` };
    // Each company files its own GST: one's credit never pays another's, so only those with tax to pay are added.
    const due = known.map((item) => ({ item, gst: item.gst![which] }));
    const paying = due.filter(({ gst }) => Number(gst.payable) > 0);
    const when = `${due[0].gst.label}${which === "thisMonth" ? " so far" : ""}`;
    return {
      text: paying.length
        ? `GST to pay for ${when}: ${paying.map(({ item, gst }) => `${item.name} ${inr(Number(gst.payable))}`).join(", ")}${paying.length > 1 ? `, ${inr(paying.reduce((sum, { gst }) => sum + Number(gst.payable), 0))} in all` : ""}.${paying.length < due.length ? ` ${due.length - paying.length === 1 ? "The other company has" : "The others have"} nothing to pay; credit in one company cannot pay another's GST.` : ""}`
        : `No GST to pay for ${when}${due.length > 1 ? " in any company" : ""}: input credit covers it.`,
      rows: due.map(({ item, gst }): [string, string] => {
        const less = [[gst.input, "input credit"], [gst.carriedIn, "credit carried in"], [gst.creditNotes, "on credit notes"]].filter(([value]) => Number(value) > 0).map(([value, label]) => ` · less ${inr(Number(value))} ${label}`).join("");
        return [item.name, `${inr(Number(gst.output))} on sales${less} · ${Number(gst.payable) > 0 ? `${inr(Number(gst.payable))} to pay` : `${inr(-Number(gst.payable))} credit left`}`];
      }),
    };
  }
  const customer = list.flatMap((item) => item.customers.map((entry) => ({ company: item, ...entry }))).find((entry) => q.includes(entry.name.toLowerCase()));
  // One of the group's own companies can be another's customer. Its name then means the company
  // ("what is owed to Malhotra Retail", "GST due at Malhotra Retail") unless the question asks what
  // it owes ("what does Malhotra Retail owe"): only then is it the customer.
  const own = customer ? list.find((item) => item.name.toLowerCase() === customer.name.toLowerCase()) : undefined;
  if (customer && own) {
    const name = customer.name.toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    if (new RegExp(`\\b(does|do|did|will)\\s+${name}\\s+(still\\s+)?(owe|pay)|${name}\\s+(still\\s+)?(owes|has to pay|must pay)`).test(q)) {
      const sellers = list.flatMap((item) => item.customers.filter((entry) => entry.name.toLowerCase() === customer.name.toLowerCase()).map((entry) => ({ company: item, ...entry })));
      return { text: `${unsupported}${own.name} is one of your own companies. What it buys from the others is shown here as their sales, not what it still owes one by one: Finance, Between your companies, matches each invoice to its bill.`, rows: sellers.map((entry): [string, string] => [`Bought from ${entry.company.name}`, `${inr(Number(entry.current))} this period before GST (${inr(Number(entry.previous))} in the same days before)`]) };
    }
  }
  if (customer && !own && /owe|overdue|outstanding|invoice|due|pay/.test(q)) {
    return { text: `${unsupported}Janus has ${whose(customer.name)} sales here, not what they owe one by one: open ${whose(customer.company.name)} Finance, Receivables for their invoices. Sales before GST this period: ${inr(Number(customer.current))} (${inr(Number(customer.previous))} in the same days before).` };
  }
  // "Top 5 customers", "top ten clients", "our 3 biggest customers": a ranked list of N (5 when the
  // ask gives none) from the per-customer sales already in the summary.
  const topN = topCustomersAsked(q);
  if (topN !== null) {
    const withBooks = scope.filter((item) => item.books);
    if (!withBooks.length) return { text: scope.some((item) => item.money) ? "No customer has invoices in this period or the same days before." : "Customers come from the books, and money is not shared with your role." };
    const rows: [string, string][] = [];
    let fewest = Infinity;
    for (const item of withBooks) {
      const sales = Number(item.books!.current.netSales);
      const buying = item.customers.filter((entry) => Number(entry.current) > 0);
      fewest = Math.min(fewest, buying.length);
      buying.slice(0, topN).forEach((entry, index) => {
        const share = sales > 0 ? `, ${Math.round((Number(entry.current) / sales) * 100)}% of sales` : "";
        rows.push([`${withBooks.length > 1 ? `${item.name} · ` : ""}${index + 1}. ${entry.name}`, `${inr(Number(entry.current))}${share} (${inr(Number(entry.previous))} in the same days before)`]);
      });
      if (!buying.length) rows.push([item.name, "No customer has invoices in this period yet"]);
    }
    // The summary carries each company's biggest buyers only (up to SUMMARY_BUYERS of them).
    const short = fewest < topN
      ? fewest >= SUMMARY_BUYERS
        ? ` I have each company's ${SUMMARY_BUYERS} biggest buyers here, so this shows ${SUMMARY_BUYERS}, not ${topN}. Every customer's sales are in Finance, under Customer Master.`
        : ` ${fewest === 0 ? "No customer" : `Only ${fewest} ${fewest === 1 ? "customer" : "customers"}`} bought in this period${withBooks.length > 1 ? " at one of the companies" : ""}, so the list is shorter than ${topN}.`
      : "";
    return { text: `${unsupported}${withBooks.length === 1 ? `The top ${topN} customers` : `Each company's top ${topN} customers`} this period, by sales before GST, with their share of sales.${short}`, rows };
  }
  if (/biggest customer|top\s+\S*\s*customer|largest customer|main customer|concentrat|depend/.test(q)) {
    const rows = scope.filter((item) => item.books && item.customers.length).map((item): [string, string] => {
      const sales = Number(item.books!.current.netSales); const top = item.customers[0];
      return [item.name, Number(top.current) > 0 ? `${top.name}: ${inr(Number(top.current))}${sales > 0 ? `, ${Math.round((Number(top.current) / sales) * 100)}% of sales` : ""}` : `${top.name} bought most before; nothing yet this period`];
    });
    if (!rows.length) return { text: scope.some((item) => item.books) ? "No customer has invoices in this period or the same days before." : "Customers come from the books, and money is not shared with your role." };
    return { text: `${unsupported}${scope.length === 1 ? "The biggest customer" : "Each company's biggest customer"} this period, by sales before GST, and their share of ${scope.length === 1 ? "sales" : "its sales"}. A share over 40% means a lot rides on one customer.`, rows };
  }
  const why = /why|reason|explain|what changed|drop|fall|fell|rise|rose|grew|declin/.test(q);
  if (why && /sale|revenue|income|turnover/.test(q)) {
    const withBooks = scope.filter((item) => item.books);
    if (!withBooks.length) return { text: "Sales come from the books, and money is not shared with your role." };
    const selling = withBooks.filter((item) => Number(item.books!.current.netSales) || Number(item.books!.previous.netSales));
    if (!selling.length) return { text: "No company has sales in the books for this period or the same days before." };
    const rows = selling.flatMap((item): [string, string][] => {
      const now = Number(item.books!.current.netSales), before = Number(item.books!.previous.netSales);
      const movers = [...item.customers].map((customer) => ({ name: customer.name, diff: Number(customer.current) - Number(customer.previous) })).filter((mover) => mover.diff !== 0).sort((a, b) => Math.abs(b.diff) - Math.abs(a.diff)).slice(0, 3);
      // A sale to one of your own companies is not growth: say what is left once it is taken out.
      const own = Number(item.intercompany?.sales ?? 0), ownBefore = Number(item.intercompany?.salesBefore ?? 0);
      const outside = own || ownBefore ? `; outside the group ${inr(outsideSales(item, "current"))} against ${inr(outsideSales(item, "previous"))}, after ${inr(own)} to your own companies` : "";
      return [[item.name, `${inr(now)} against ${inr(before)} in the same days before (${now >= before ? "+" : "−"}${inr(Math.abs(now - before))})${outside}`], ...movers.map((mover): [string, string] => [`↳ customer ${mover.name}`, `${mover.diff > 0 ? "+" : "−"}${inr(Math.abs(mover.diff))}`])];
    });
    return { text: "Sales against the same days before, with the customers who moved most. Sales are invoices before GST.", rows };
  }
  if (why && /lead|enquir|inquir/.test(q)) {
    const rows = scope.flatMap((item): [string, string][] => {
      const movers = item.leadSources.filter((source) => source.current !== source.previous).sort((a, b) => Math.abs(b.current - b.previous) - Math.abs(a.current - a.previous)).slice(0, 3);
      return [[item.name, `${item.period.current.leads} leads against ${item.period.previous.leads} in the same days before`], ...movers.map((source): [string, string] => [`↳ from ${source.source.replace(/_/g, " ")}`, `${source.current} against ${source.previous}`])];
    });
    return { text: "Leads against the same days before, by the channel they came from.", rows };
  }
  // Performance is profit and sales; "needs you most" (below) is what is wrong today. A question can ask either.
  if (/perform|worst|weakest|best|strongest|doing (well|badly|poorly)/.test(q) && !/need|attention|win rate|pipeline|lead|customer/.test(q)) {
    // A holding company or one not trading yet is not ranked on sales; it is named as left out.
    const withBooks = scope.filter((item) => item.books && sells(item));
    const leftOut = scope.filter((item) => item.books && !sells(item));
    const outText = leftOut.length ? ` Left out, as they do not sell: ${leftOut.map((item) => `${item.name} (${businessName(item).toLowerCase()})`).join(", ")}.` : "";
    if (!withBooks.length) return { text: leftOut.length ? `None of these companies sells, so none is ranked on sales and profit.${outText} Ask which company needs you most instead.` : "Performance is judged on sales and profit from the books, and money is not shared with your role. Ask which company needs you most instead." };
    const best = /best|strongest|well/.test(q);
    const scored = withBooks.map((item) => {
      // The change is judged on sales outside the group, as on the Overview.
      const now = outsideSales(item, "current"), before = outsideSales(item, "previous"), profit = Number(item.books!.current.profitBeforePayroll);
      const pay = period ? payrollFor(item, period) : null;
      // The customer who moved sales most in the direction asked about: the biggest rise for "best", fall for "worst".
      const mover = [...item.customers].map((customer) => ({ name: customer.name, diff: Number(customer.current) - Number(customer.previous) })).sort((a, b) => best ? b.diff - a.diff : a.diff - b.diff)[0];
      return { item, now, before, sales: Number(item.books!.current.netSales), profit, pay, after: pay === null ? profit : profit - pay, mover };
    });
    const ranked = scored.sort((a, b) => best ? b.after - a.after : a.after - b.after);
    const pick = ranked[0];
    const change = (row: typeof pick) => row.before > 0 ? `${row.now >= row.before ? "+" : "−"}${Math.abs(Math.round(((row.now - row.before) / row.before) * 100))}% on the same days before${row.sales !== row.now ? ", on sales outside the group" : ""}` : "nothing in the same days before";
    const margin = (row: typeof pick) => row.sales > 0 ? `${Math.round((row.profit / row.sales) * 100)}% margin before salaries` : "no sales";
    const profitText = (row: typeof pick) => row.pay === null ? `${inr(row.profit)} profit, salaries unknown` : `about ${inr(row.after)} after ${inr(row.pay)} of salaries (estimate)`;
    const reasons = [`sales ${inr(pick.sales)} (${change(pick)})`, margin(pick), profitText(pick), ...(pick.mover && (best ? pick.mover.diff > 0 : pick.mover.diff < 0) ? [`its biggest ${best ? "rise" : "fall"} is ${pick.mover.name}, ${best ? "+" : "−"}${inr(Math.abs(pick.mover.diff))}`] : [])];
    return {
      text: `${unsupported}${withBooks.length === 1 ? `${pick.item.name} in ${period?.label ?? "this period"}` : `${pick.item.name} is performing ${best ? "best" : "worst"} in ${period?.label ?? "this period"}, ranked on profit after salaries`}: ${reasons.join("; ")}. Sales are invoices before GST, as each company recorded them.${outText}`,
      rows: ranked.map((row): [string, string] => [row.item.name, `${profitText(row)} · sales ${inr(row.sales)}, ${change(row)} · ${margin(row)}`]),
    };
  }
  if (/risk|exposure|threat|danger|vulnerab/.test(q)) {
    const today = todayIst();
    // A legal limit comes first, then money at stake (largest first), then share-of-sales risks,
    // whose amount is sales, not money lost, so it is not ranked against the others.
    type Risk = { company: string; text: string; amount: number; tier: number };
    const risks = scope.flatMap((item): Risk[] => {
      const found: Risk[] = [];
      const add = (amount: number, text: string, tier = 1) => { if (amount > 0) found.push({ company: item.name, text, amount, tier }); };
      if (item.businessModel === "import_export" && item.money?.unpaidOver9MonthsInvoices) add(Number(item.money.unpaidOver9Months), `${inr(Number(item.money.unpaidOver9Months))} of export money ${femaAge(item.money.unpaidOver9MonthsInvoices, item.money.unpaidOldestMonths ?? 0)} on ${item.money.unpaidOver9MonthsInvoices} invoice${item.money.unpaidOver9MonthsInvoices === 1 ? "" : "s"}, past FEMA's 9-month limit: the bank reports it to the RBI`, 0);
      if (item.money) {
        add(Number(item.money.ageing.over60), `${inr(Number(item.money.ageing.over60))} owed by customers more than 60 days late (${inr(Number(item.money.overdue))} past due in all)`);
        add(Number(item.money.payableLate), `${inr(Number(item.money.payableLate))} of supplier bills already late`);
      }
      if (item.cash?.runwayMonths !== null && item.cash?.runwayMonths !== undefined && item.cash.runwayMonths < 3 && item.cash.monthlyBurn) {
        add(Number(item.cash.monthlyBurn) * 3 - Number(item.cash.total ?? 0), `cash lasts about ${item.cash.runwayMonths.toFixed(1)} months: ${inr(Number(item.cash.total ?? 0))} in the bank, ${inr(Number(item.cash.monthlyBurn))} a month more going out than coming in`);
      }
      if (item.books && period) {
        const pay = payrollFor(item, period);
        const after = Number(item.books.current.profitBeforePayroll) - (pay ?? 0);
        add(-after, `losing about ${inr(-after)} in ${period.label} ${pay === null ? "before salaries" : "after salaries (estimate)"}`);
      }
      if (item.tds && item.tds.dueOn < today) add(Number(item.tds.toDeposit), `${inr(Number(item.tds.toDeposit))} of TDS for ${item.tds.label} not deposited, due ${day(item.tds.dueOn)}: interest runs at 1.5% a month`);
      if (item.gst) add(Number(item.gst.lastMonth.payable), `${inr(Number(item.gst.lastMonth.payable))} of GST for ${item.gst.lastMonth.label} to pay with GSTR-3B`);
      const top = item.customers[0], sales = Number(item.books?.current.netSales ?? 0);
      if (top && sales > 0 && Number(top.current) / sales > 0.4) add(Number(top.current), `${Math.round((Number(top.current) / sales) * 100)}% of sales come from one customer, ${top.name}`, 2);
      return found;
    }).sort((a, b) => a.tier - b.tier || b.amount - a.amount);
    if (!scope.some((item) => item.money || item.books)) return { text: "Financial risks come from the books, and money is not shared with your role." };
    const asOf = /quarter|year|month/.test(q) ? "These are as of today, not by period: what is owed, late or short right now. " : "";
    return { text: risks.length ? `${asOf}${risks.length} financial risk${risks.length === 1 ? "" : "s"} across ${named ? named.name : "your companies"}: legal limits first, then the largest amount, then reliance on one customer.` : `${asOf}No financial risk shows in the figures: nothing more than 60 days late, no late bills, no loss, cash for at least 3 months, and no tax left to deposit.`, rows: risks.map((risk) => [risk.company, risk.text]) };
  }
  if (/struggl|behind|needs? (me|you|us) most|most attention|which company.*(attention|first|help)/.test(q)) {
    const order = { red: 0, amber: 1, green: 2 };
    const ranked = [...scope].sort((a, b) => order[a.health?.status ?? "green"] - order[b.health?.status ?? "green"] || (b.health?.reasons.length ?? 0) - (a.health?.reasons.length ?? 0));
    const first = ranked[0];
    return { text: first?.health && first.health.status !== "green" ? `${first.name} needs you most: ${first.health.reasons[0]}.` : "Every company is on track right now.", rows: ranked.map((item) => [item.name, item.health ? `${healthWord[item.health.status]}${item.health.reasons.length ? ` · ${item.health.reasons.join("; ")}` : ""}` : "—"]) };
  }
  const lossAsked = /\bloss(es)?\b|\blosing\b|\bin the red\b|\blost money\b/.test(q);
  if (lossAsked || /profit|margin|profitab/.test(q)) {
    const withBooks = scope.filter((item) => item.books && sells(item));
    const notSelling = scope.filter((item) => item.books && !sells(item));
    if (!withBooks.length) return { text: notSelling.length ? `None of these companies sells, so there is no profit from sales to compare: ${notSelling.map((item) => `${item.name} (${businessName(item).toLowerCase()})`).join(", ")}.` : "Profit comes from the books, and money is not shared with your role." };
    if (withBooks.every((item) => Number(item.books!.current.netSales) === 0 && Number(item.books!.current.costs) === 0)) {
      const won = withBooks.reduce((sum, item) => sum + (item.dealValueHidden ? 0 : Number(item.period.current.wonValue)), 0);
      return { text: unsupported + `No invoices or supplier bills are recorded${named ? ` at ${named.name}` : ""} this period, so there is no profit to work out. Profit is counted from invoices and bills in Finance & Accounting.${won > 0 ? ` Deals worth ${inr(won)} were won this period, but they count once they are invoiced.` : ""}` };
    }
    // "Which company made a loss": the companies below zero, before salaries and after them.
    const after = (item: PortfolioCompany) => { const pay = period ? payrollFor(item, period) : null; return pay === null ? null : Number(item.books!.current.profitBeforePayroll) - pay; };
    const names = (items: PortfolioCompany[]) => items.map((item) => item.name).join(", ");
    const lossBefore = withBooks.filter((item) => Number(item.books!.current.profitBeforePayroll) < 0);
    const lossAfter = withBooks.filter((item) => !lossBefore.includes(item) && (after(item) ?? 0) < 0);
    const losses = lossAsked ? `${lossBefore.length ? `${names(lossBefore)} made a loss before salaries` : "No company made a loss before salaries"}${lossAfter.length ? `; after salaries (an estimate), ${names(lossAfter)} ${lossAfter.length === 1 ? "is" : "are"} below zero` : ""}. ` : "";
    return { text: `${losses}Profit this period: sales before GST less supplier bills, then less salaries where they are in HR (an estimate, as salaries are not booked yet).${notSelling.length ? ` Left out, as they do not sell: ${notSelling.map((item) => `${item.name} (${businessName(item).toLowerCase()})`).join(", ")}.` : ""}`, rows: withBooks.map((item) => { const sales = Number(item.books!.current.netSales), profit = Number(item.books!.current.profitBeforePayroll); const pay = period ? payrollFor(item, period) : null; return [item.name, `${inr(profit)} before salaries on ${inr(sales)} of sales${sales > 0 ? ` (${Math.round((profit / sales) * 100)}% margin)` : ""}${pay === null ? " · salaries unknown" : ` · about ${inr(profit - pay)} after ${inr(pay)} of salaries`}`]; }) };
  }
  if (/attention|urgent|need|worry|problem|health|red|what should (i|we) do|where (should|do) (i|we) start|priorit|focus on|to do today/.test(q)) {
    const items = attentionOf(scope);
    return { text: items.length ? `${items.length} thing${items.length === 1 ? " needs" : "s need"} you${named ? ` at ${named.name}` : ""}, most urgent first.` : "Nothing needs you right now.", rows: items.slice(0, 8).map((item) => [item.company.name, item.text]) };
  }
  if (/\b(workflow|automation|automat\w*)\b/.test(q)) {
    const wf = scope.flatMap((item) => item.approvals.filter((entry) => /workflow/i.test(entry.label)).map((entry): [string, string] => [item.name, `${entry.count} ${(entry.count === 1 ? entry.one : entry.label).toLowerCase()} waiting`]));
    const all = scope.flatMap((item) => item.approvals.map((entry): [string, string] => [item.name, `${entry.count} ${(entry.count === 1 ? entry.one : entry.label).toLowerCase()}`]));
    return { text: wf.length ? `${wf.reduce((sum, [, text]) => sum + parseInt(text), 0)} workflow run${wf.length === 1 && wf[0][1].startsWith("1 ") ? " is" : "s are"} waiting for a decision. Manage them in Workflows under AI.` : all.length ? `No workflow runs are waiting${named ? ` at ${named.name}` : ""}. Other approvals waiting:` : `No workflows or approvals are waiting${named ? ` at ${named.name}` : ""}. Set up automations in Workflows under AI.`, rows: wf.length ? wf : all };
  }
  if (/approv|waiting|pending|decide/.test(q)) {
    const rows = scope.flatMap((item) => item.approvals.map((entry): [string, string] => [item.name, `${entry.count} ${(entry.count === 1 ? entry.one : entry.label).toLowerCase()}`]));
    return { text: rows.length ? "These are waiting for a decision." : "No approvals are waiting.", rows };
  }
  if (/payroll|salary|salaries/.test(q)) {
    // One person's pay is never answered here, nor swapped for the company's whole payroll.
    const whose = (/\b([a-z]+)['’]s?\s+(?:monthly\s+|current\s+)?(?:salary|pay|ctc)\b/.exec(q) ?? /\b(?:salary|pay|ctc)\s+(?:of|for)\s+([a-z]+)\b/.exec(q))?.[1];
    if (whose && !/^(company|business|group|everyone|everybody|team|staff|month|year|quarter|the|all|this|last|each|every|our|my|today|january|february|march|april|may|june|july|august|september|october|november|december)$/.test(whose) && !list.some((item) => item.name.toLowerCase().split(/\s+/).includes(whose))) return { matched: false, text: "I can't show one person's pay here. If your role includes salaries, open HR & People, Payroll." };
    const best = top((item) => item.people?.monthlyPayroll, (item) => Number(item.people?.monthlyPayroll ?? 0));
    if (!best) return { text: "Payroll is not shared with your role." };
    // Salaries are recorded a month at a time; a longer span is worked out and said to be an estimate.
    const span = /quarter/.test(q) ? 3 : /year|annual/.test(q) ? 12 : 1;
    const spanText = span === 1 ? "" : ` That is about ${inr(scope.reduce((sum, item) => sum + Number(item.people?.monthlyPayroll ?? 0), 0) * span)} for ${span === 3 ? "a quarter" : "a year"} at today's salaries, an estimate: salaries are not booked yet.`;
    return { text: unsupported + (named ? `${named.name} pays ${inr(Number(named.people?.monthlyPayroll ?? 0))} a month.` : `${best.name} has the heaviest payroll, ${inr(Number(best.people!.monthlyPayroll))} a month.`) + spanText, rows: scope.map((item): [string, string] => [item.name, Number(item.people?.monthlyPayroll ?? 0) > 0 ? `${inr(Number(item.people!.monthlyPayroll))} a month · ${item.people!.headcount} people` : "No salaries in HR yet"]) };
  }
  if (/people|headcount|staff|employee/.test(q)) return { text: `${scope.reduce((sum, item) => sum + (item.people?.headcount ?? 0), 0)} people${named ? ` at ${named.name}` : " across the companies"}.`, rows: scope.map((item) => [item.name, `${item.people?.headcount ?? 0} people · ${item.people?.onLeaveToday ?? 0} on leave today`]) };
  // Money that came in is not money owed: "how much did we collect" answers the payments received.
  if (/\bcollect(ed|ion|ions)?\b|\b(payments?|money) (received|came in|collected)\b|\bhow much (did we|have we) (get|got|receive)/.test(q)) {
    const known = scope.filter((item) => item.period.current.collected !== null);
    if (!known.length) return { text: "Money collected is not shared with your role." };
    const collected = known.reduce((sum, item) => sum + Number(item.period.current.collected ?? 0), 0);
    const before = known.reduce((sum, item) => sum + Number(item.period.previous.collected ?? 0), 0);
    const owed = known.reduce((sum, item) => sum + Number(item.money?.receivable ?? 0), 0);
    const when = period?.label ? ` in ${period.label}` : " this period";
    return {
      text: unsupported + `${collected ? `${inr(collected)} was collected` : "Nothing was collected"}${when}${named ? ` at ${named.name}` : ""}: payments received against invoices (${inr(before)} in the same days before).${known.some((item) => item.money) ? ` Customers still owe ${inr(owed)}.` : ""}`,
      rows: known.map((item): [string, string] => [item.name, `${inr(Number(item.period.current.collected ?? 0))} collected · ${inr(Number(item.period.current.invoiced ?? 0))} invoiced${item.money ? ` · ${inr(Number(item.money.receivable))} still owed` : ""}`]),
    };
  }
  if (/owe|receivable|overdue|outstanding/.test(q)) {
    const rows = scope.filter((item) => item.money).map((item): [string, string] => [item.name, `${inr(Number(item.money!.receivable))} owed · ${inr(Number(item.money!.overdue))} overdue`]);
    return rows.length ? { text: `Customers owe ${inr(scope.reduce((sum, item) => sum + Number(item.money?.receivable ?? 0), 0))} in all.`, rows } : { text: "Money is not shared with your role." };
  }
  if (/stock|inventory|reorder|expir/.test(q)) {
    const items = scope.reduce((sum, item) => sum + (item.stock?.items ?? 0), 0);
    const low = scope.reduce((sum, item) => sum + (item.stock?.belowReorder ?? 0), 0), expiring = scope.reduce((sum, item) => sum + (item.stock?.expiringBatches ?? 0), 0);
    if (!items) return { text: `No stock items are recorded${named ? ` at ${named.name}` : ""} yet, so there is nothing to check. Add them in Operations & Inventory.` };
    return { text: low || expiring ? `${low} item${low === 1 ? " is" : "s are"} at or under the reorder level, and ${expiring} batch${expiring === 1 ? "" : "es"} expire${expiring === 1 ? "s" : ""} in the next 30 days.` : `None of the ${items} items is at or under its reorder level, and no batch expires in the next 30 days.`, rows: scope.map((item) => [item.name, `${item.stock?.items ?? 0} items · ${item.stock?.belowReorder ?? 0} at or under reorder · ${item.stock?.expiringBatches ?? 0} batches expiring in 30 days`]) };
  }
  if (/project|delivery|milestone|late|accept/.test(q)) {
    const active = scope.reduce((sum, item) => sum + (item.delivery?.activeProjects ?? 0), 0), late = scope.reduce((sum, item) => sum + (item.delivery?.lateProjects ?? 0), 0);
    if (!active) return { text: `No project is active${named ? ` at ${named.name}` : ""}. Projects show here once they are in Projects & Delivery.` };
    return { text: `${active} project${active === 1 ? " is" : "s are"} active${late ? `, ${late} of them late` : ", none late"}.`, rows: scope.map((item) => [item.name, `${item.delivery?.activeProjects ?? 0} active · ${item.delivery?.lateProjects ?? 0} late · ${item.delivery?.overdueMilestones ?? 0} milestones past due · ${item.delivery?.overdueTasks ?? 0} tasks overdue · ${item.delivery?.awaitingAcceptance ?? 0} waiting for the customer to accept`]) };
  }
  if (/gst|tds|compliance|filing|due/.test(q)) {
    const untracked = scope.filter((item) => !item.complianceSetUp);
    if (untracked.length === scope.length) return { text: `No filings are tracked${named ? ` for ${named.name}` : ""} yet, so I cannot tell you what is due. Choose what it files (GST, TDS, PF and the rest) in Portfolio, Compliance, and Janus will track each due date.` };
    const rows = scope.flatMap((item) => item.compliance.filter((due) => due.status === "overdue" || due.status === "due_soon").map((due): [string, string] => [item.name, `${due.label} for ${due.period}, due ${day(due.dueOn)}${due.status === "overdue" ? " (past due, not recorded as filed)" : ""}`]));
    const gap = untracked.length ? ` No filings are tracked for ${untracked.map((item) => item.name).join(", ")}.` : "";
    return { text: (rows.length ? "Filings past due or due this week." : "No tracked filing is past due or due this week.") + gap, rows };
  }
  // Where leads came from: the period's count by source, as the summary has it.
  const source = SOURCE_WORDS.exec(q)?.[0];
  if (source || /\bsources?\b|\b(come|came) from\b|\bkahan se\b/.test(q)) {
    const shorter = /\b(today|yesterday|this week|last week|aaj)\b/.exec(q)?.[0];
    if (shorter) return { matched: false, text: `I have leads by source for ${period?.label ?? "the period chosen above"} only, not "${shorter}". Ask Janus Intelligence in CRM & Sales, which answers by source for today, this week or this month.` };
    const counts = new Map<string, number>();
    for (const item of scope) for (const line of item.leadSources ?? []) counts.set(line.source, (counts.get(line.source) ?? 0) + line.current);
    const lines = [...counts].filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
    const total = lines.reduce((sum, [, n]) => sum + n, 0);
    const when = period?.label ? `in ${period.label}` : "this period";
    const rows = lines.map(([key, n]): [string, string] => [sourceName(key), `${n} lead${n === 1 ? "" : "s"}`]);
    const byConversion = /conver|win rate|won/.test(q) ? " Conversion by source is answered by Janus Intelligence in CRM & Sales." : "";
    if (source) {
      const key = sourceKey(source);
      const n = counts.get(key) ?? 0;
      return { text: unsupported + `${n ? `${n} lead${n === 1 ? "" : "s"} came from ${sourceName(key)}` : `No lead came from ${sourceName(key)}`} ${when}${named ? ` at ${named.name}` : ""}.${total && total !== n ? ` All ${total} by source:` : ""}${byConversion}`, rows: total !== n ? rows : [] };
    }
    return { text: unsupported + (total ? `${total} new lead${total === 1 ? "" : "s"} ${when}${named ? ` at ${named.name}` : ""}, by source.` : `No lead came in ${period?.label ?? "this period"}.`) + byConversion, rows };
  }
  // This period against the same days before it: the figures the summary already carries.
  if (/\b(compare|comparison|vs\.?|versus|against|than)\b.*\b(last|previous|before)\b|\b(last|previous) (month|quarter|year)\b.*\b(vs\.?|versus|compared?)\b|\bmonth[\s-](on|over)[\s-]month\b/.test(q)) {
    const figure = (item: PortfolioCompany, side: "current" | "previous") => { const f = item.period[side]; return `${f.leads} leads · ${f.wonDeals} won${item.dealValueHidden ? "" : ` (${inr(Number(f.wonValue))})`}${f.invoiced !== null ? ` · ${inr(Number(f.invoiced))} invoiced` : ""}${f.collected !== null ? ` · ${inr(Number(f.collected))} collected` : ""}`; };
    return {
      text: `${period ? `${period.label} so far, against the same days before it (${day(period.previousStart)} to ${day(period.previousEnd)})` : "This period against the same days before it"}. To compare other periods, switch the period above.`,
      rows: scope.flatMap((item): [string, string][] => [[`${scope.length > 1 ? `${item.name}: ` : ""}Now`, figure(item, "current")], [`↳ Before`, figure(item, "previous")]]),
    };
  }
  if (/win rate|conversion|close rate|convert/.test(q) || (/\bleads?\b/.test(q) && /\b(won|win|closed?)\b/.test(q))) {
    const funnels = scope.filter((item) => item.funnel?.current.leads);
    if (funnels.length && !/all time|ever/.test(q)) {
      const sum = (key: keyof FunnelStep) => funnels.reduce((total, item) => total + item.funnel!.current[key], 0);
      const leads = sum("leads"), won = sum("won"), lost = sum("lost");
      const pct = (part: number) => `${Math.round((part / leads) * 100)}%`;
      return {
        text: unsupported + `Of the ${leads} lead${leads === 1 ? "" : "s"} that came in this period, ${won} ${won === 1 ? "has" : "have"} been won (${pct(won)}), ${lost} lost (${pct(lost)}) and ${leads - won - lost} ${leads - won - lost === 1 ? "is" : "are"} still open. A recent lead has had less time to close.`,
        rows: funnels.map((item): [string, string] => { const f = item.funnel!.current; return [item.name, `${f.leads} leads in · ${f.qualified} qualified or further · ${f.proposal} at proposal or further · ${f.won} won · ${f.lost} lost · all time: ${winRateText(item)}`]; }),
      };
    }
    // Ranked only from RATE_MINIMUM closed deals, as on Analytics: one won deal is not a 100% win rate.
    const ranked = scope.filter((item) => item.crm.wonDeals + item.crm.lostDeals >= RATE_MINIMUM).sort((a, b) => (winRate(b) ?? 0) - (winRate(a) ?? 0));
    const pick = /worst|lowest|weakest/.test(q) ? ranked[ranked.length - 1] : ranked[0];
    return { text: named ? `${named.name} wins ${winRateText(named)} of the deals it has closed, all time.` : pick ? `${pick.name} has the ${/worst|lowest|weakest/.test(q) ? "lowest" : "best"} win rate, ${winRate(pick)}% of ${pick.crm.wonDeals + pick.crm.lostDeals} closed deals, all time.` : `No company has ${RATE_MINIMUM} closed deals yet, so no win rate is ranked.`, rows: scope.map((item) => [item.name, `${winRateText(item)} · ${item.crm.wonDeals} won, ${item.crm.lostDeals} lost`]) };
  }
  // Sales in all are the books' invoices before GST, never the pipeline.
  if (/\b(sales|revenue|turnover|bikri)\b/.test(q) && !/pipeline|\bdeals?\b|\bleads?\b|customer/.test(q) && !NARROWER.test(q)) {
    const known = scope.filter((item) => item.books);
    if (!known.length) return { text: "Sales come from the books, and money is not shared with your role." };
    const between = known.reduce((sum, item) => sum + Number(item.books!.current.netSales) - outsideSales(item, "current"), 0);
    return {
      text: `${unsupported}Sales in ${period?.label ?? "this period"}: ${inr(known.reduce((sum, item) => sum + outsideSales(item, "current"), 0))}, invoices before GST less credit notes${between > 0 ? `, leaving out ${inr(between)} sold between your companies` : ""}. In the same days before: ${inr(known.reduce((sum, item) => sum + outsideSales(item, "previous"), 0))}.`,
      rows: known.map((item): [string, string] => [item.name, `${inr(Number(item.books!.current.netSales))} (${inr(Number(item.books!.previous.netSales))} in the same days before)`]),
    };
  }
  // The pipeline in all, only for a question about them: an ask the figures cannot meet
  // ("leads by city", "deals closing next week") is said plainly below, not given this line.
  if (/lead|pipeline|deal|won|sales|revenue|best|bika|bikri/.test(q) && !/customer/.test(q) && !NARROWER.test(q)) {
    const best = top((item) => item.dealValueHidden ? null : item.crm, (item) => Number(item.crm.pipelineValue));
    const rows = scope.map((item): [string, string] => [item.name, `${item.period.current.leads} leads this period · ${dealMoney(item, Number(item.crm.pipelineValue))} open · ${dealMoney(item, Number(item.crm.wonValue))} won`]);
    if (named?.dealValueHidden) return { text: `${named.name} has ${named.crm.openDeals} open deal${named.crm.openDeals === 1 ? "" : "s"} and has won ${named.crm.wonDeals}. Deal value is hidden for your role.`, rows };
    if (!named && !best) return { text: "Deal value is hidden for your role, so no company is ranked by its pipeline.", rows };
    return { text: named ? `${named.name} has ${inr(Number(named.crm.pipelineValue))} open in ${named.crm.openDeals} deal${named.crm.openDeals === 1 ? "" : "s"} and has won ${inr(Number(named.crm.wonValue))}.` : `${best?.name} holds the largest open pipeline, ${inr(Number(best?.crm.pipelineValue ?? 0))}.`, rows };
  }
  if (one) return { matched: false, text: `I can't answer that from ${whose(named!.name)} records yet, and I will not guess. I can answer about what needs you, sales and why they changed, leads, where they came from and who owns them, conversion, follow-ups due, this period against the days before, profit, money collected and owed, cash, supplier bills, approvals, workflows, people, leave, claims and payroll, stock, projects, support tickets, GST and filings.` };
  return { matched: false, text: "I can't answer that from your records yet, and I will not guess. I answer from the figures on the Portfolio: why sales or leads changed, where leads came from, money collected, which company performs best or worst, which needs you most, financial risks, profit, what needs you, approvals, workflows, money owed, people, leave, claims and payroll, stock, delivery, support tickets, supplier bills, cash, GST and filings. Name a company to narrow it." };
}

/** Narrowing the pipeline line has no figure for: by a group, a list of records, a time span. */
const NARROWER = /\bby (city|state|product|item|category|industry|week|day|month|stage|source|rep|person|owner)\b|\b(which|list|show)\b.*\b(leads|deals)\b|\b(next|last|this) week\b|\b(today|yesterday|tomorrow)\b|\b(closing|closes|close date|stuck|slipp\w*)\b/;

const SOURCE_WORDS = /\b(indiamart|india mart|justdial|just dial|tradeindia|trade india|website|web form|whatsapp|facebook|instagram|referrals?|csv|webhook)\b/;
/** A source as people write it, to its key in the records ("India Mart" → indiamart). */
export function sourceKey(word: string) {
  const w = word.toLowerCase().replace(/\s+/g, "");
  return w === "facebook" ? "meta_lead_ads" : w === "instagram" ? "instagram_dm" : w === "csv" ? "csv_import" : w === "webform" ? "website" : w.replace(/s$/, "") === "referral" ? "referral" : w;
}
const SOURCE_NAMES: Record<string, string> = { indiamart: "IndiaMART", justdial: "JustDial", tradeindia: "TradeIndia", whatsapp: "WhatsApp", csv_import: "CSV import", meta_lead_ads: "Meta lead ads", instagram_dm: "Instagram", phone_call: "Phone call", api: "API" };
export const sourceName = (key: string) => SOURCE_NAMES[key] ?? key.replaceAll("_", " ").replace(/^\w/, (c) => c.toUpperCase());

/**
 * Asks these answers cannot meet yet, said plainly with where to get them, instead of the nearest
 * figure: charts and files, stuck deals and the pipeline by stage (CRM & Sales answers those).
 */
export function notYet(q: string): Answer | null {
  if (/\b(chart|graph|plot|export|excel|xlsx|spreadsheet|download)\b|\bas (a )?(csv|pdf)\b/.test(q)) {
    return { matched: false, text: "I can't draw charts or make files in this chat yet. Export thread saves this conversation as text, and the figures behind each answer are on the Business and Sales Analytics pages." };
  }
  if (/\bdeals?\b/.test(q) && /\b(stuck|stall\w*|slipp\w*|past (the )?close|overdue)\b/.test(q)) {
    return { matched: false, text: "Stuck deals are not in these Business figures. Ask Janus Intelligence in CRM & Sales “Which deals are stuck?”: it lists open deals past their close date or with nothing done for 14 days." };
  }
  if (/\bstages?\b|\bstage[\s-]?wise\b/.test(q)) {
    return { matched: false, text: "The pipeline by stage is not in these Business figures. Ask Janus Intelligence in CRM & Sales “What is the pipeline by stage?”: it gives deals and value at each stage." };
  }
  return null;
}

const STOP = new Set("a an and are as at be but by can do does did for from has have how i in is it its me my of on or our so that the their them there these they this to us was we what when where which who why will with you your".split(" "));
/** The words that carry a question's meaning, singular: "Refunds?" gives "refund". */
const words = (text: string) => new Set(text.toLowerCase().split(/[^a-z0-9]+/).filter((word) => word.length > 2 && !STOP.has(word)).map((word) => word.length > 4 && word.endsWith("s") && !word.endsWith("ss") ? word.slice(0, -1) : word));

/**
 * For a question the records cannot answer: the facts and document passages the owner approved that
 * share its words, best first. Janus quotes them as they were written and never adds to them.
 */
export function answerFromKnowledge(question: string, items: PortfolioKnowledgeItem[], fallback: Answer): Answer {
  const asked = words(question);
  const found = items
    .filter((item) => item.status === "approved")
    .map((item) => ({ item, score: [...words(`${item.title} ${item.body}`)].filter((word) => asked.has(word)).length }))
    .filter((entry, index, all) => entry.score > 0 && all.findIndex((other) => other.item.body.trim().toLowerCase() === entry.item.body.trim().toLowerCase()) === index)
    .sort((a, b) => b.score - a.score)
    .slice(0, 3);
  if (!found.length) return fallback;
  return {
    knowledge: true,
    text: `From what you told Janus${found.every((entry) => entry.item.company === found[0].item.company) ? ` about ${found[0].item.company}` : ""}, word for word:`,
    rows: found.map(({ item }): [string, string] => [item.kind === "fact" ? "Fact" : item.title, item.body]),
  };
}

/** How many buyers per company the summary carries (backend portfolio/summary.py: customers). */
const SUMMARY_BUYERS = 8;
const NUMBER_WORDS: Record<string, number> = { one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10, twelve: 12, fifteen: 15, twenty: 20 };

/** N from "top 5 customers", "top ten clients", "5 biggest customers" (5 when no number); null when not asked. */
export function topCustomersAsked(q: string): number | null {
  const n = "(\\d{1,3}|" + Object.keys(NUMBER_WORDS).join("|") + ")";
  const who = "(?:customers|clients|buyers)";
  const asked = q.match(new RegExp(`\\b${n}\\s+(?:top|biggest|largest|best)\\s+${who}\\b`)) ?? q.match(new RegExp(`\\b(?:top|biggest|largest|best)\\s+(?:${n}\\s+)?${who}\\b`));
  if (!asked) return null;
  const said = asked[1];
  if (!said) return 5;
  const value = NUMBER_WORDS[said] ?? Number(said);
  return Number.isFinite(value) && value > 0 ? Math.min(value, 50) : 5;
}
