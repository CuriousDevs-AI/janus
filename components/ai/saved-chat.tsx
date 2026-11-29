"use client";

import * as React from "react";
import { History, Lock, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { useApi } from "@/lib/api/use-api";
import { sidebarLink } from "@/components/ai/assistant-chat";

/** One kept question and its answer, from /ai/chats/{workspace}. */
export interface SavedTurn { id: string; question: string; answer: string; meta: Record<string, unknown>; createdAt: string }

/**
 * A person's own Janus Intelligence chat in a workspace, kept on the server so it survives a
 * reload. Only they can read it: the database refuses everyone else, owners and admins included.
 */
export function useSavedChat(workspace: string | null) {
  const saved = useApi<SavedTurn[]>(workspace ? `/ai/chats/${workspace}` : null);
  const reload = saved.reload;
  /** Keeps a question answered on the page; a failure only means it is not kept. */
  const keep = React.useCallback(async (question: string, answer: string, meta: Record<string, unknown> = {}) => {
    if (!workspace) return;
    try { await api(`/ai/chats/${workspace}`, { method: "POST", body: JSON.stringify({ question: question.slice(0, 2000), answer: answer.slice(0, 8000), meta }) }); reload(); }
    catch { /* not kept; the answer is still on the page */ }
  }, [workspace, reload]);
  const forget = React.useCallback(async () => {
    if (!workspace) return false;
    try { await api(`/ai/chats/${workspace}`, { method: "DELETE" }); reload(); toast.success("Your chat here is cleared."); return true; }
    catch (error) { toast.error(message(error)); return false; }
  }, [workspace, reload]);
  return { turns: saved.data, loading: saved.loading, reload, keep, forget };
}

/** The side panel's recent questions, newest first, each asked again with a click. */
export function RecentQuestions({ turns, onAsk, disabled }: { turns: SavedTurn[] | undefined; onAsk: (question: string) => void; disabled?: boolean }) {
  const recent = [...new Map([...(turns ?? [])].reverse().map((turn) => [turn.question.trim().toLowerCase(), turn.question])).values()].slice(0, 8);
  if (!recent.length) return null;
  return <div>
    <p className="mb-1.5 flex items-center gap-1.5 px-0.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground"><History className="size-3" aria-hidden />Recent</p>
    <ul className="flex flex-col">{recent.map((question) => <li key={question}>
      <button type="button" disabled={disabled} onClick={() => onAsk(question)} title={question} className="w-full truncate rounded-lg px-2 py-1.5 text-left text-[12px] text-foreground/80 transition-colors hover:bg-surface-2 hover:text-foreground disabled:opacity-40">{question}</button>
    </li>)}</ul>
  </div>;
}

/** The side panel's footer lines about the kept chat: who can see it, and clearing it. */
export function PrivateChatFooter({ hasSaved, onForget }: { hasSaved: boolean; onForget: () => void }) {
  return <>
    <p className="flex items-start gap-2 px-2.5 py-1.5 text-[11px] leading-snug text-muted-foreground"><Lock className="mt-0.5 size-3 shrink-0" aria-hidden />Only you can see this chat. Not your manager, not an admin.</p>
    {hasSaved && <button type="button" className={sidebarLink} onClick={onForget}><Trash2 className="size-3.5 shrink-0" />Forget history</button>}
  </>;
}
