import type { Metadata } from "next";
import type { PublicQuote } from "@/lib/api/quotes-types";
import { TOKEN, upstream } from "../upstream";
import { CustomerQuote } from "./customer-quote";

export const metadata: Metadata = {
  title: "Quotation",
  robots: { index: false, follow: false, nocache: true },
  referrer: "no-referrer",
};

function Notice({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center gap-2 p-6 text-center">
      <h1 className="text-lg font-semibold">{title}</h1>
      {children && <div className="text-sm text-muted-foreground">{children}</div>}
    </main>
  );
}

/** The customer's quotation link: no account needed. Outside the signed-in app. */
export default async function QuoteLink({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  if (!TOKEN.test(token)) return <Notice title="This link is not valid">Ask the seller to send it again.</Notice>;
  const response = await upstream(token).catch(() => null);
  if (!response) return <Notice title="We could not load this quotation">Check your connection and reload the page.</Notice>;
  if (response.status === 429) return <Notice title="Too many tries">Please try again in an hour.</Notice>;
  if (!response.ok) return <Notice title="This link is not valid or was withdrawn">Ask the seller to send it again.</Notice>;
  const quote = (await response.json()) as PublicQuote;
  return <CustomerQuote token={token} initial={quote} />;
}
