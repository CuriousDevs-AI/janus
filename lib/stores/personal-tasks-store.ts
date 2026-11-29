"use client";

import * as React from "react";
import { create } from "zustand";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import { userScoped } from "@/lib/stores/user-scoped";

/**
 * My notes: your own notes, tasks and reminders. They are kept on the server (/me/notes), private to
 * you and the same in every company and browser. This store is the screen's copy: each change shows
 * at once and is saved straight away; if a save fails the notes are read again from the server.
 */
export type NoteKind = "note" | "task" | "reminder";

export interface PersonalTask {
  id: string;
  kind: NoteKind;
  title: string;
  body: string;
  dueDate: string;
  completed: boolean;
  completedAt?: string;
  createdAt: string;
  updatedAt: string;
  pinned: boolean;
  color: NoteColor;
  tags: string[];
}

export type NoteColor = "default" | "blue" | "green" | "amber" | "rose" | "purple";

export const NOTE_COLORS: Record<NoteColor, { bg: string; border: string; label: string }> = {
  default: { bg: "bg-surface", border: "border-border", label: "Default" },
  blue: { bg: "bg-blue-50 dark:bg-blue-950/30", border: "border-blue-200 dark:border-blue-800", label: "Blue" },
  green: { bg: "bg-emerald-50 dark:bg-emerald-950/30", border: "border-emerald-200 dark:border-emerald-800", label: "Green" },
  amber: { bg: "bg-amber-50 dark:bg-amber-950/30", border: "border-amber-200 dark:border-amber-800", label: "Amber" },
  rose: { bg: "bg-rose-50 dark:bg-rose-950/30", border: "border-rose-200 dark:border-rose-800", label: "Rose" },
  purple: { bg: "bg-purple-50 dark:bg-purple-950/30", border: "border-purple-200 dark:border-purple-800", label: "Purple" },
};

type Patch = Partial<Pick<PersonalTask, "title" | "body" | "dueDate" | "pinned" | "color" | "tags">>;

interface PersonalTasksState {
  tasks: PersonalTask[];
  /** "loading" until the server's copy is in; "error" when it could not be read. */
  status: "idle" | "loading" | "ready" | "error";
  load: () => Promise<void>;
  addNote: (text: string) => void;
  addReminder: (text: string, dueDate?: string) => void;
  addTask: (title: string, dueDate: string) => string | null;
  toggleTask: (id: string) => void;
  deleteTask: (id: string) => void;
  updateTask: (id: string, patch: Patch) => void;
}

/** The notes this browser kept before they lived on the server; moved there once, then cleared. */
const LEGACY_KEY = () => userScoped("janus.personal-tasks.v1");
// A note added on this screen gets its server id once saved; changes made before then wait for it.
const saving = new Map<string, Promise<string>>();
let reading: Promise<void> | null = null;

function stamp() {
  return new Date().toISOString();
}

function toServer(task: Pick<PersonalTask, "kind" | "title" | "body" | "dueDate" | "completed" | "pinned" | "color" | "tags"> & { createdAt?: string; completedAt?: string }) {
  return {
    kind: task.kind,
    title: task.title.slice(0, 500),
    body: task.body.slice(0, 5000),
    dueDate: task.dueDate || null,
    completed: task.completed,
    pinned: task.pinned,
    color: task.color,
    tags: task.tags.map((tag) => tag.trim().slice(0, 40)).filter(Boolean).slice(0, 20),
    ...(task.createdAt ? { createdAt: task.createdAt } : {}),
    ...(task.completedAt ? { completedAt: task.completedAt } : {}),
  };
}

function patchToServer(patch: Patch & { completed?: boolean }) {
  const out: Record<string, unknown> = { ...patch };
  if ("dueDate" in patch) out.dueDate = patch.dueDate || null;
  return out;
}

async function realId(id: string): Promise<string> {
  return saving.get(id) ?? id;
}

export const usePersonalTasksStore = create<PersonalTasksState>()((set, get) => {
  function failed(error: unknown) {
    toast.error(`Your notes could not be saved: ${message(error)}`);
    void get().load();
  }

  function add(kind: NoteKind, title: string, dueDate: string) {
    const now = stamp();
    const temp = `new-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    const task: PersonalTask = { id: temp, kind, title, body: "", dueDate, completed: false, createdAt: now, updatedAt: now, pinned: false, color: "default", tags: [] };
    set((state) => ({ tasks: [...state.tasks, task] }));
    const saved = api<PersonalTask>("/me/notes", { method: "POST", body: JSON.stringify(toServer(task)) })
      .then((created) => {
        set((state) => ({ tasks: state.tasks.map((item) => (item.id === temp ? { ...created, ...pick(item, created) } : item)) }));
        return created.id;
      });
    saving.set(temp, saved);
    saved.catch(failed).finally(() => window.setTimeout(() => saving.delete(temp), 60_000));
  }

  /** Changes made on screen before the server answered stay on screen. */
  function pick(local: PersonalTask, server: PersonalTask): Partial<PersonalTask> {
    return local.updatedAt > server.updatedAt ? { body: local.body, color: local.color, pinned: local.pinned, tags: local.tags, title: local.title } : {};
  }

  async function read() {
    if (get().status === "idle") set({ status: "loading" });
    try {
        let rows = await api<PersonalTask[]>("/me/notes");
        // Move what this browser kept before, once.
        let legacy: PersonalTask[] = [];
        try { legacy = (JSON.parse(window.localStorage.getItem(LEGACY_KEY()) ?? "null")?.state?.tasks ?? []) as PersonalTask[]; } catch { legacy = []; }
        const moving = legacy.filter((item) => item && typeof item.title === "string" && item.title.trim());
        if (moving.length) {
          const moved = await api<PersonalTask[]>("/me/notes/import", {
            method: "POST",
            body: JSON.stringify(moving.slice(0, 500).map((item) => toServer({ ...item, kind: item.kind ?? "task", body: item.body ?? "", tags: item.tags ?? [], color: item.color ?? "default", pinned: Boolean(item.pinned) }))),
          });
          rows = [...rows, ...moved];
          toast.success(`${moved.length} ${moved.length === 1 ? "note" : "notes"} from this browser moved to your account.`);
        }
        try { window.localStorage.removeItem(LEGACY_KEY()); } catch { /* private mode */ }
        set({ tasks: rows, status: "ready" });
    } catch (error) {
      set({ status: "error" });
      toast.error(`Your notes could not be read: ${message(error)}`);
    }
  }

  return {
    tasks: [],
    status: "idle",
    load: () => {
      // One read at a time, so notes kept in this browser are never moved twice.
      reading ??= read().finally(() => { reading = null; });
      return reading;
    },
    addNote: (text) => {
      const trimmed = text.trim();
      if (trimmed) add("note", trimmed, "");
    },
    addReminder: (text, dueDate) => {
      const trimmed = text.trim();
      if (trimmed) add("reminder", trimmed, dueDate ?? "");
    },
    addTask: (title, dueDate) => {
      const trimmed = title.trim();
      if (!trimmed) return "Enter a task title.";
      if (!dueDate) return "Pick a due date.";
      add("task", trimmed, dueDate);
      return null;
    },
    toggleTask: (id) => {
      const current = get().tasks.find((item) => item.id === id);
      if (!current) return;
      const completed = !current.completed;
      set((state) => ({ tasks: state.tasks.map((t) => (t.id === id ? { ...t, completed, completedAt: completed ? stamp() : undefined, updatedAt: stamp() } : t)) }));
      void realId(id).then((server) => api(`/me/notes/${server}`, { method: "PATCH", body: JSON.stringify({ completed }) })).catch(failed);
    },
    deleteTask: (id) => {
      set((state) => ({ tasks: state.tasks.filter((t) => t.id !== id) }));
      void realId(id).then((server) => api(`/me/notes/${server}`, { method: "DELETE" })).catch(failed);
    },
    updateTask: (id, patch) => {
      set((state) => ({ tasks: state.tasks.map((t) => (t.id === id ? { ...t, ...patch, updatedAt: stamp() } : t)) }));
      void realId(id).then((server) => api(`/me/notes/${server}`, { method: "PATCH", body: JSON.stringify(patchToServer(patch)) })).catch(failed);
    },
  };
});

/** Reads your notes from the server once per visit to the page. */
export function useMyNotes() {
  const status = usePersonalTasksStore((s) => s.status);
  const load = usePersonalTasksStore((s) => s.load);
  React.useEffect(() => { void load(); }, [load]);
  return status;
}
