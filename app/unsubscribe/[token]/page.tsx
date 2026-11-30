import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { CheckCircle2, MailX } from "lucide-react";

export const metadata: Metadata = { title: "Unsubscribe", robots: { index: false, follow: false } };

const TOKEN = /^\d{1,18}:\d{1,18}:(email|whatsapp):[a-f0-9]{32}$/;

interface Info {
  company: string;
  email: string;
  unsubscribed: boolean;
}

const api = () => process.env.JANUS_API_URL || "http://127.0.0.1:8000";

async function lookup(token: string): Promise<Info | null> {
  if (!TOKEN.test(token)) return null;
  try {
    const response = await fetch(`${api()}/v1/unsubscribe/${encodeURIComponent(token)}`, { cache: "no-store", signal: AbortSignal.timeout(10000) });
    return response.ok ? ((await response.json()) as Info) : null;
  } catch {
    return null;
  }
}

/**
 * The page an email's "Unsubscribe" link opens. Nobody signs in: the signed link says who. The
 * button sends the same one-click request a mail app sends from the List-Unsubscribe header.
 */
export default async function UnsubscribePage({ params, searchParams }: { params: Promise<{ token: string }>; searchParams: Promise<{ failed?: string }> }) {
  const raw = (await params).token;
  let token = raw;
  try {
    token = decodeURIComponent(raw);
  } catch {
    token = raw;
  }
  const { failed } = await searchParams;
  const info = await lookup(token);

  async function confirm() {
    "use server";
    if (!TOKEN.test(token)) redirect("/unsubscribe/invalid");
    let ok = false;
    try {
      const response = await fetch(`${api()}/v1/unsubscribe/${encodeURIComponent(token)}`, { method: "POST", cache: "no-store", signal: AbortSignal.timeout(10000) });
      ok = response.ok;
    } catch {
      ok = false;
    }
    // The token holds only digits, letters and colons, so it goes back into the address as it is.
    redirect(`/unsubscribe/${token}?${ok ? "done" : "failed"}=1`);
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4 py-10">
      <div className="flex w-full max-w-md flex-col gap-4 border border-border bg-surface p-6 text-[14px]">
        {!info ? (
          <>
            <MailX className="size-6 text-muted-foreground" aria-hidden />
            <h1 className="text-[18px] font-semibold">This link does not work</h1>
            <p className="text-muted-foreground">It may be incomplete or out of date. Reply to the email and ask to be taken off the list; the business must stop.</p>
          </>
        ) : info.unsubscribed ? (
          <>
            <CheckCircle2 className="size-6 text-success" aria-hidden />
            <h1 className="text-[18px] font-semibold">You are unsubscribed</h1>
            <p className="text-muted-foreground">
              {info.company || "This business"} will not send more follow-up emails to {info.email}. If this was a mistake, write to them and ask to be added back.
            </p>
          </>
        ) : (
          <>
            <MailX className="size-6 text-muted-foreground" aria-hidden />
            <h1 className="text-[18px] font-semibold">Stop emails from {info.company || "this business"}?</h1>
            <p className="text-muted-foreground">Follow-up emails to {info.email} will stop. You can still write to them yourself.</p>
            {failed && <p role="alert" className="text-[13px] text-danger">That did not go through. Please try again.</p>}
            <form action={confirm}>
              <button type="submit" className="inline-flex h-10 w-full items-center justify-center bg-accent px-4 text-[14px] font-medium text-accent-foreground hover:bg-accent/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                Unsubscribe
              </button>
            </form>
          </>
        )}
        <p className="text-xs text-muted-foreground">Sent with Janus.</p>
      </div>
    </main>
  );
}
