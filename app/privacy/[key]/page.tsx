import type { Metadata } from "next";
import { RequestForm } from "../privacy-ui";

export const metadata: Metadata = {
  title: "Privacy request",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

const KEY = /^[A-Za-z0-9_-]{16,40}$/;

type FormInfo = {
  company: string;
  grievanceName: string;
  grievanceEmail: string;
  retentionNote: string;
  dueDays: number;
  kinds: { key: string; label: string }[];
};

function Shell({ company, children }: { company?: string; children: React.ReactNode }) {
  return (
    <main className="mx-auto flex min-h-screen w-full max-w-xl flex-col gap-4 bg-background px-4 py-6 sm:py-10">
      {company && <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{company}</p>}
      {children}
      <p className="mt-auto pt-6 text-center text-[11px] text-muted-foreground">Privacy requests by Janus</p>
    </main>
  );
}

/**
 * A company's public privacy request form (DPDP Act 2023): a person asks to see, correct or erase
 * their data, raises a grievance or names a nominee. No account; they confirm by email.
 */
export default async function PrivacyRequestPage({ params }: PageProps<"/privacy/[key]">) {
  const { key } = await params;
  const unavailable = <Shell><h1 className="text-lg font-semibold">This form is not available</h1><p className="text-sm text-muted-foreground">The link may be old or the business has switched the form off. Write to the business directly.</p></Shell>;
  if (!KEY.test(key)) return unavailable;
  const origin = process.env.JANUS_API_URL || "http://127.0.0.1:8000";
  const response = await fetch(`${origin}/v1/public/privacy/${key}`, { cache: "no-store", signal: AbortSignal.timeout(15000) }).catch(() => null);
  if (!response) return <Shell><h1 className="text-lg font-semibold">We could not load this page</h1><p className="text-sm text-muted-foreground">Check your connection and reload the page.</p></Shell>;
  if (!response.ok) return unavailable;
  const info = (await response.json()) as FormInfo;
  return (
    <Shell company={info.company}>
      <section className="flex flex-col gap-2">
        <h1 className="text-lg font-semibold">Your data with {info.company}</h1>
        <p className="text-sm text-muted-foreground">Under India&apos;s Digital Personal Data Protection Act, 2023 you can ask {info.company} for a summary of the personal data they hold about you, to correct or erase it, to name a nominee, or raise a grievance. They aim to answer within {info.dueDays} days of you confirming your email.</p>
      </section>
      <RequestForm formKey={key} kinds={info.kinds} />
      <section className="flex flex-col gap-1 border border-border p-4 text-sm">
        <p className="font-medium">Grievance Officer</p>
        <p className="text-muted-foreground">{info.grievanceName} · <a className="text-accent hover:underline" href={`mailto:${info.grievanceEmail}`}>{info.grievanceEmail}</a></p>
        {info.retentionNote && <><p className="mt-2 font-medium">How long they keep data</p><p className="whitespace-pre-line text-muted-foreground">{info.retentionNote}</p></>}
        <p className="mt-2 text-xs text-muted-foreground">If you are not satisfied with their answer, you may complain to the Data Protection Board of India.</p>
      </section>
    </Shell>
  );
}
