"use client";
import { useEffect, useRef } from "react";
import { api } from "@/lib/api/client";

export interface ChatEvent {
  id: string;
  conversationId: string;
  kind: "message" | "conversation" | "members";
}

interface Feed { cursor: string; events: ChatEvent[] }

const POLL_MS = 10_000;

/**
 * Live changes to the chats this person may see. Server-sent events, resumed from the last id
 * after any drop, so nothing is missed; while the stream is down it reads the same feed every
 * few seconds instead. Before reconnecting it makes one ordinary request, which renews an
 * expired sign-in (a stream cannot).
 */
export function useChatEvents(onEvents: (events: ChatEvent[]) => void, enabled = true) {
  const handler = useRef(onEvents);
  useEffect(() => { handler.current = onEvents; }, [onEvents]);

  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let cursor = "";
    let source: EventSource | undefined;
    let poll: number | undefined;
    let reopen: number | undefined;
    let delay = 2000;

    const deliver = (events: ChatEvent[]) => {
      if (events.length) handler.current(events);
    };
    const catchUp = async () => {
      if (!cursor) return;
      try {
        const feed = await api<Feed>(`/whatsapp/events?after=${cursor}`);
        cursor = feed.cursor;
        deliver(feed.events);
      } catch { /* the next attempt tries again */ }
    };
    const open = async () => {
      if (stopped) return;
      try {
        if (!cursor) cursor = (await api<Feed>("/whatsapp/events")).cursor;
        else await catchUp();
      } catch { /* offline or signed out: retry below */ }
      if (stopped) return;
      source = new EventSource(`/api/backend/whatsapp/stream${cursor ? `?after=${cursor}` : ""}`);
      source.addEventListener("open", () => {
        delay = 2000;
        if (poll !== undefined) window.clearInterval(poll);
        poll = undefined;
      });
      source.addEventListener("chat", (event) => {
        const item = JSON.parse((event as MessageEvent<string>).data) as ChatEvent;
        cursor = item.id;
        deliver([item]);
      });
      source.onerror = () => {
        // The browser retries a dropped stream by itself; a refused one (signed out) is closed.
        if (source?.readyState !== EventSource.CLOSED) return;
        source.close();
        if (stopped) return;
        if (poll === undefined) poll = window.setInterval(catchUp, POLL_MS);
        reopen = window.setTimeout(open, delay);
        delay = Math.min(delay * 2, 30_000);
      };
    };
    void open();
    return () => {
      stopped = true;
      source?.close();
      if (poll !== undefined) window.clearInterval(poll);
      window.clearTimeout(reopen);
    };
  }, [enabled]);
}
