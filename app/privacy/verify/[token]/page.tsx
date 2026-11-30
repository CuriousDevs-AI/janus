import type { Metadata } from "next";
import { ConfirmRequest } from "../../privacy-ui";

export const metadata: Metadata = {
  title: "Confirm your privacy request",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

const TOKEN = /^[A-Za-z0-9_-]{30,80}$/;

/**
 * The link emailed after a privacy request. It confirms only when the person presses the button,
 * so a mail scanner opening the link does not confirm it for them.
 */
export default async function ConfirmPrivacyRequest({ params }: PageProps<"/privacy/verify/[token]">) {
  const { token } = await params;
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-md flex-col justify-center gap-4 bg-background px-4 py-10">
      {TOKEN.test(token) ? <ConfirmRequest token={token} /> : (
        <section className="flex flex-col gap-2 border border-border bg-surface p-4">
          <h1 className="text-[18px] font-semibold">This link does not work</h1>
          <p className="text-sm text-muted-foreground">It may be incomplete. Copy the whole link from the email, or send the request again.</p>
        </section>
      )}
      <p className="text-center text-[11px] text-muted-foreground">Privacy requests by Janus</p>
    </main>
  );
}
