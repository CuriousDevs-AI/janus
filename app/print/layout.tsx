import { SessionProvider } from "@/components/auth/session-provider";

/** Pages meant for paper or PDF: signed in, but without the app's sidebar and header. */
export default function PrintLayout({ children }: { children: React.ReactNode }) {
  return (
    <SessionProvider>
      <div className="min-h-screen bg-surface-2 print:bg-white">{children}</div>
    </SessionProvider>
  );
}
