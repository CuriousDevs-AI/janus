"use client";

import * as React from "react";
import { useSession } from "@/components/auth/session-provider";

/**
 * Recording a browser call on the agent's side (only when the company records browser calls and
 * the customer agreed on the call page; the server checks both again on upload).
 *
 * - One stereo file made with Web Audio: the agent's microphone on the left channel (0), the
 *   customer's audio on the right (1), so the transcript knows who spoke
 *   (backend/janus_api/callintel/jobs.py, BROWSER_CHANNELS).
 * - Opus in WebM where the browser has it, else Ogg or MP4 (Safari): the server converts any of them.
 * - Every 5 seconds the recorded part is also kept in this browser (IndexedDB). After the call the
 *   file is uploaded and the kept parts removed. If the tab closes mid-call, the parts recorded so
 *   far are uploaded the next time this person opens Janus here (PendingCallUploads); parts older
 *   than 3 days, or for a call the server refuses, are removed.
 */

const DB_NAME = "janus-call-recordings";
const SLICE_MS = 5000;
const KEEP_MS = 3 * 24 * 3600 * 1000;
// A recording still being made in another tab is left alone until it has been quiet this long.
const QUIET_MS = 60 * 1000;
const TYPES = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm", "audio/mp4"];

interface CallMeta { callId: string; owner: string; mime: string; updatedAt: number }
interface Chunk { key: string; callId: string; seq: number; data: Blob }

export function canRecord() {
  return typeof window !== "undefined" && typeof MediaRecorder !== "undefined" && typeof AudioContext !== "undefined";
}

function pickType() {
  return TYPES.find((type) => MediaRecorder.isTypeSupported(type)) ?? "";
}

let opening: Promise<IDBDatabase> | null = null;
function openDb(): Promise<IDBDatabase> {
  if (typeof indexedDB === "undefined") return Promise.reject(new Error("No IndexedDB"));
  opening ??= new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains("calls")) db.createObjectStore("calls", { keyPath: "callId" });
      if (!db.objectStoreNames.contains("chunks")) db.createObjectStore("chunks", { keyPath: "key" }).createIndex("callId", "callId");
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => { opening = null; reject(request.error); };
  });
  return opening;
}

function done(tx: IDBTransaction) {
  return new Promise<void>((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

async function keepChunk(meta: CallMeta, seq: number, data: Blob) {
  const db = await openDb();
  const tx = db.transaction(["calls", "chunks"], "readwrite");
  tx.objectStore("calls").put(meta);
  tx.objectStore("chunks").put({ key: `${meta.callId}:${String(seq).padStart(6, "0")}`, callId: meta.callId, seq, data } satisfies Chunk);
  await done(tx);
}

async function forget(callId: string) {
  const db = await openDb();
  const tx = db.transaction(["calls", "chunks"], "readwrite");
  tx.objectStore("calls").delete(callId);
  tx.objectStore("chunks").delete(IDBKeyRange.bound(`${callId}:`, `${callId}:￿`));
  await done(tx);
}

async function kept(): Promise<{ meta: CallMeta; blob: Blob }[]> {
  const db = await openDb();
  const tx = db.transaction(["calls", "chunks"], "readonly");
  const metas = await new Promise<CallMeta[]>((resolve, reject) => {
    const request = tx.objectStore("calls").getAll();
    request.onsuccess = () => resolve(request.result as CallMeta[]);
    request.onerror = () => reject(request.error);
  });
  const out: { meta: CallMeta; blob: Blob }[] = [];
  for (const meta of metas) {
    const chunks = await new Promise<Chunk[]>((resolve, reject) => {
      const request = tx.objectStore("chunks").index("callId").getAll(meta.callId);
      request.onsuccess = () => resolve(request.result as Chunk[]);
      request.onerror = () => reject(request.error);
    });
    chunks.sort((a, b) => a.seq - b.seq);
    out.push({ meta, blob: new Blob(chunks.map((c) => c.data), { type: meta.mime }) });
  }
  return out;
}

export type UploadResult = { ok: true } | { ok: false; final: boolean; message: string };

/** Sends the recording for this call. "final" when the server refused it for good (no consent, …). */
export async function uploadRecording(callId: string, blob: Blob): Promise<UploadResult> {
  const send = () =>
    fetch(`/api/backend/calls/${encodeURIComponent(callId)}/recording`, {
      method: "POST",
      headers: { "Content-Type": blob.type || "audio/webm" },
      body: blob,
      credentials: "same-origin",
      cache: "no-store",
    });
  try {
    let response = await send();
    if (response.status === 401) {
      await fetch("/api/backend/auth/refresh", { method: "POST" }).catch(() => undefined);
      response = await send();
    }
    if (response.ok) return { ok: true };
    const data = (await response.json().catch(() => null)) as { error?: { message?: string } } | null;
    const text = data?.error?.message || `The server answered ${response.status}.`;
    // Already saved, refused (no consent, switched off, not this person's call) or not audio: done.
    return { ok: false, final: response.status >= 400 && response.status < 500 && response.status !== 401 && response.status !== 429, message: text };
  } catch {
    return { ok: false, final: false, message: "No connection to Janus." };
  }
}

/** Uploads what earlier tabs recorded for this person and could not send. */
export async function uploadKept(owner: string) {
  let rows: { meta: CallMeta; blob: Blob }[];
  try {
    rows = await kept();
  } catch {
    return;
  }
  for (const { meta, blob } of rows) {
    const age = Date.now() - meta.updatedAt;
    if (age > KEEP_MS) { await forget(meta.callId).catch(() => undefined); continue; }
    if (meta.owner !== owner || age < QUIET_MS) continue;
    if (!blob.size) { await forget(meta.callId).catch(() => undefined); continue; }
    const result = await uploadRecording(meta.callId, blob);
    if (result.ok || result.final) await forget(meta.callId).catch(() => undefined);
  }
}

/** Mounted once in the app: sends recordings a closed tab left behind. Renders nothing. */
export function PendingCallUploads() {
  const session = useSession();
  const owner = `${session.tenant.id}:${session.user.id}`;
  React.useEffect(() => {
    if (typeof indexedDB === "undefined") return;
    const timer = setTimeout(() => void uploadKept(owner), 4000);
    return () => clearTimeout(timer);
  }, [owner]);
  return null;
}

export interface CallRecorder {
  /** The customer's audio changed (they rejoined): record the new one on the right channel. */
  setRemote(stream: MediaStream): void;
  /** Ends the recording: the whole file, also kept in this browser until it is uploaded. */
  stop(): Promise<Blob>;
  /** Ends the recording and throws it away (the customer took back their consent). */
  discard(): Promise<void>;
  /** Asks for the part recorded so far to be kept now (the tab is closing). */
  flush(): void;
  callId: string;
}

/** Starts recording: the agent's microphone left, the customer right. */
export function startRecording(callId: string, owner: string, mic: MediaStream | null, remote: MediaStream): CallRecorder {
  const context = new AudioContext();
  void context.resume().catch(() => undefined);
  const merger = context.createChannelMerger(2);
  const destination = context.createMediaStreamDestination();
  destination.channelCount = 2;
  merger.connect(destination);
  // Each merger input is one channel: a stereo source is mixed down to it.
  if (mic && mic.getAudioTracks().length) context.createMediaStreamSource(mic).connect(merger, 0, 0);
  let remoteSource = context.createMediaStreamSource(remote);
  remoteSource.connect(merger, 0, 1);

  const type = pickType();
  const recorder = new MediaRecorder(destination.stream, { ...(type ? { mimeType: type } : {}), audioBitsPerSecond: 48000 });
  const mime = (recorder.mimeType || type || "audio/webm").split(";")[0];
  const meta: CallMeta = { callId, owner, mime, updatedAt: Date.now() };
  const parts: Blob[] = [];
  let seq = 0;
  let dropped = false;
  recorder.ondataavailable = (event) => {
    if (dropped || !event.data.size) return;
    parts.push(event.data);
    meta.updatedAt = Date.now();
    void keepChunk({ ...meta }, seq++, event.data).catch(() => undefined);
  };
  recorder.start(SLICE_MS);

  const finish = () =>
    new Promise<void>((resolve) => {
      if (recorder.state === "inactive") { resolve(); return; }
      recorder.addEventListener("stop", () => resolve(), { once: true });
      recorder.stop();
    }).finally(() => void context.close().catch(() => undefined));

  return {
    callId,
    setRemote(stream) {
      try { remoteSource.disconnect(); } catch { /* already gone */ }
      remoteSource = context.createMediaStreamSource(stream);
      remoteSource.connect(merger, 0, 1);
    },
    async stop() {
      await finish();
      return new Blob(parts, { type: mime });
    },
    async discard() {
      dropped = true;
      await finish();
      parts.length = 0;
      await forget(callId).catch(() => undefined);
    },
    flush() {
      if (recorder.state === "recording") recorder.requestData();
    },
  };
}

/** After a successful upload: the copy kept in this browser goes. */
export async function forgetRecording(callId: string) {
  await forget(callId).catch(() => undefined);
}
