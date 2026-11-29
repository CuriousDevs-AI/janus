"use client";
import Link from "next/link";
import { can } from "@/lib/permissions";
import { useApi } from "@/lib/api/use-api";
import type { WhatsAppConnection } from "@/lib/api/types";
import { useSession } from "@/components/auth/session-provider";
import { ConnectNumber } from "@/components/chat/connect-number";
import { NumbersManager } from "@/components/chat/numbers-manager";
import { Button } from "@/components/ui/button";

export default function WhatsAppSetup() {
  const session = useSession();
  const allowed = can(session, "sources:manage") && !!session.user.email_verified_at;
  const numbers = useApi<WhatsAppConnection[]>(allowed ? "/whatsapp/numbers" : null);
  const list = numbers.data ?? [];
  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-5 p-4 md:p-6">
      <Link href="/lead-sources" className="text-xs text-muted-foreground">
        ← Lead Sources
      </Link>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">WhatsApp and email</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Connect WhatsApp numbers and email inboxes. Every customer chat becomes a lead with an owner, in the
            number&apos;s or inbox&apos;s CRM workspace.
          </p>
        </div>
        {list.length > 0 && (
          <Button size="sm" variant="secondary" asChild>
            <Link href="/inbox">Open chats</Link>
          </Button>
        )}
      </div>
      {!allowed ? (
        <p className="text-sm">A verified owner or admin can connect WhatsApp numbers.</p>
      ) : (
        <>
          {numbers.error && <p role="alert" className="text-sm text-danger">{numbers.error}</p>}
          {numbers.loading && !numbers.data && <p role="status" className="text-sm">Loading numbers…</p>}
          {list.length > 0 && <NumbersManager key={list.map((n) => n.id).join()} numbers={list} onChanged={numbers.reload} />}
          <ConnectNumber first={list.length === 0} onConnected={numbers.reload} />
        </>
      )}
    </div>
  );
}
