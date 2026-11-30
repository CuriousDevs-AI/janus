import type { Metadata } from "next";
import type { ManagedBooking } from "@/lib/api/booking-types";
import { ManageBooking, Shell } from "../../booking-ui";
import { MANAGE_TOKEN, upstream } from "../../upstream";

export const metadata: Metadata = {
  title: "Your booking",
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

/** The customer's link to see, reschedule or cancel their booking (signed; no account). */
export default async function ManageLink({ params }: PageProps<"/b/m/[token]">) {
  const { token } = await params;
  if (!MANAGE_TOKEN.test(token)) return <Notice title="This link is not valid">Use the link from your confirmation.</Notice>;
  const response = await upstream(`manage/${token}`).catch(() => null);
  if (!response) return <Notice title="We could not load your booking">Check your connection and reload the page.</Notice>;
  if (!response.ok) return <Notice title="This link is not valid">Use the link from your confirmation.</Notice>;
  const booking = (await response.json()) as ManagedBooking;
  return (
    <Shell company={booking.company}>
      <ManageBooking token={token} initial={booking} />
    </Shell>
  );
}
