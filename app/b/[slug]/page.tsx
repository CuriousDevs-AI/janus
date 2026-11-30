import type { Metadata } from "next";
import type { PublicBookingPage } from "@/lib/api/booking-types";
import { BookingFlow, Shell, Summary } from "../booking-ui";
import { SLUG, upstream } from "../upstream";

export const metadata: Metadata = {
  title: "Book a time",
  robots: { index: false, follow: false },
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

/** A public booking page: no account needed. Outside the signed-in app. */
export default async function BookingLink({ params }: PageProps<"/b/[slug]">) {
  const { slug } = await params;
  if (!SLUG.test(slug)) return <Notice title="This booking link is not valid">Ask the person who sent it for a new link.</Notice>;
  const response = await upstream(slug).catch(() => null);
  if (!response) return <Notice title="We could not load this page">Check your connection and reload the page.</Notice>;
  if (response.status === 429) return <Notice title="This page is busy">Please try again in a little while.</Notice>;
  if (!response.ok) return <Notice title="This booking link is not valid or was turned off">Ask the person who sent it for a new link.</Notice>;
  const page = (await response.json()) as PublicBookingPage;
  const minutes = page.durations.length > 1 ? `${page.durations.join(", ")} minutes` : `${page.durations[0]} minutes`;
  return (
    <Shell company={page.company}>
      <Summary title={page.title} host={page.host} minutes={minutes} location={page.locationLabel} description={page.description} />
      <BookingFlow slug={slug} page={page} />
    </Shell>
  );
}
