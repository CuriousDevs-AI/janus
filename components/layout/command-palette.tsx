"use client";

import * as React from "react";
import { useEffect, useCallback } from "react";
import { Building2, FileSpreadsheet, FileText, Handshake, Keyboard, LayoutGrid, NotebookPen, Plus, UserRound } from "lucide-react";
import { businessHome, portfolioHome } from "@/lib/company/company";
import { useRouter } from "next/navigation";
import { useUIStore } from "@/lib/stores/ui-store";
import { appendWorkspace, getNavSectionsForWorkspace, listsItem, type NavSection } from "@/lib/nav-config";
import type { WorkspaceId } from "@/lib/workspace-config";
import { useApi } from "@/lib/api/use-api";
import { useWorkspace } from "@/components/layout/workspace-context";
import { useSession } from "@/components/auth/session-provider";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { toast } from "sonner";
import { message } from "@/lib/api/client";
import { switchTenant } from "@/lib/company/live-company";
import { openableWorkspaces, seesPortfolio } from "@/lib/access";
import { opensDuringSetup, setupHolds } from "@/lib/company/setup-steps";
import { can } from "@/lib/permissions";
import {
  Command,
  CommandInput,
  CommandList,
  CommandEmpty,
  CommandGroup,
  CommandItem,
  CommandShortcut,
} from "@/components/ui/command";

/**
 * Every word typed must appear in the entry (its page and workspace name), so "Leave" finds the
 * Leave pages and not every page whose letters happen to spell it; a page whose name starts with
 * it comes first, then the menus' own order (this workspace first).
 */
function matchWords(value: string, search: string) {
  const text = value.toLowerCase();
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.every((word) => text.includes(word))) return 0;
  return text.startsWith(words[0] ?? "") ? 1 : 0.5;
}

/** CRM & Sales is switched off for this company, so its records cannot be opened. */
function crmOff(spaces: Array<{ type: string; status: string }> | undefined) {
  return spaces?.some((space) => space.type === "crm_sales" && space.status !== "active") ?? false;
}

function isInputFocused() {
  const el = document.activeElement;
  if (!el) return false;
  const tag = el.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if ((el as HTMLElement).isContentEditable) return true;
  return false;
}

export function CommandPalette() {
  const router = useRouter();
  const open = useUIStore((s) => s.commandPaletteOpen);
  const setOpen = useUIStore((s) => s.setCommandPaletteOpen);
  const [shortcutsOpen, setShortcutsOpen] = React.useState(false);
  const { workspaceId, workspace } = useWorkspace();
  const session = useSession();
  const canWriteLeads = can(session, "leads:write");
  // Importing needs what the Leads page's Import button and the import API need.
  const canImportLeads = can(session, "sources:manage");
  // While setup is unfinished most pages only send the Owner back to it: those are not offered.
  const setup = useApi<{ completedSteps: string[]; setupCompleted: boolean }>(open && session.role === "owner" ? "/business/setup" : null);
  const held = setupHolds(session.role, setup.data);
  // The pages of a workspace this person may open, with the permissions its menu checks.
  const allowed = (sections: NavSection[]) => sections
    .map((section) => ({
      ...section,
      items: section.items.filter(
        (item) => listsItem(item, session) && (!held || opensDuringSetup(item.href)),
      ),
    }))
    .filter((section) => section.items.length > 0);
  const navSections = allowed(getNavSectionsForWorkspace(workspaceId));
  // Every other workspace the person may open, as the sidebar's switcher lists them, so ⌘K finds
  // "Leave" from CRM or "Business" anywhere; read only while the palette is open.
  const switchedOn = useApi<Array<{ type: string; name: string; description: string; status: string }>>(open ? "/workspaces" : null);
  const elsewhere = openableWorkspaces(switchedOn.data, Boolean(switchedOn.data), session.permissions)
    .filter((item) => item.id !== workspaceId)
    .map((item) => ({ ...item, items: allowed(getNavSectionsForWorkspace(item.id as WorkspaceId) ?? []).flatMap((section) => section.items) }))
    .filter((item) => item.items.length > 0);

  // Customers, deals and quotes by name or number, for people who may open CRM & Sales.
  const [typed, setTyped] = React.useState("");
  const [asked, setAsked] = React.useState("");
  useEffect(() => { const t = setTimeout(() => setAsked(typed.trim()), 250); return () => clearTimeout(t); }, [typed]);
  const [wasOpen, setWasOpen] = React.useState(open);
  if (wasOpen !== open) { setWasOpen(open); setTyped(""); setAsked(""); }
  const searching = open && !held && asked.length >= 2 && can(session, "leads:read_own") && !crmOff(switchedOn.data);
  const q = encodeURIComponent(asked.slice(0, 80));
  const customers = useApi<Array<{ contactId: string; name: string }>>(searching ? `/customers?limit=5&q=${q}` : null);
  const deals = useApi<Array<{ id: string; name: string; customerName: string }>>(searching ? `/deals?limit=5&q=${q}` : null);
  const quotes = useApi<{ items: Array<{ id: string; number: string }> }>(searching ? `/quotes?limit=5&q=${q}` : null);
  const records = !searching ? [] : [
    ...(customers.data ?? []).map((c) => ({ key: `customer-${c.contactId}`, icon: UserRound, label: c.name || "Unnamed customer", detail: "Customer", href: `/customers/${c.contactId}?workspace=crm-sales` })),
    ...(deals.data ?? []).map((d) => ({ key: `deal-${d.id}`, icon: Handshake, label: d.name, detail: `Deal · ${d.customerName}`, href: `/deals/${d.id}?workspace=crm-sales` })),
    ...(quotes.data?.items ?? []).map((item) => ({ key: `quote-${item.id}`, icon: FileText, label: item.number, detail: "Quote", href: `/quotes/${item.id}?workspace=crm-sales` })),
  ];

  const go = useCallback((href: string) => { setOpen(false); router.push(href); }, [setOpen, router]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.key === "k" && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        setOpen(!useUIStore.getState().commandPaletteOpen);
        return;
      }
      if (isInputFocused()) return;
      if (event.key === "/" && !event.metaKey && !event.ctrlKey && !event.altKey) {
        event.preventDefault();
        setOpen(true);
        return;
      }
      if (event.key === "?" && !event.metaKey && !event.ctrlKey) {
        event.preventDefault();
        setShortcutsOpen((v) => !v);
        return;
      }
    };
    document.addEventListener("keydown", handler);
    return () => document.removeEventListener("keydown", handler);
  }, [setOpen]);

  return (
    <>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="p-0">
          <DialogTitle className="sr-only">Go to a page in {workspace.name} or another workspace</DialogTitle>
          <Command filter={matchWords}>
            <CommandInput placeholder="A page, customer, deal or quote…" value={typed} onValueChange={setTyped} />
            <CommandList>
              <CommandEmpty>No results found.</CommandEmpty>
              {/* Found by the server (a phone or quote number matches too), so each carries the typed text and always fits. */}
              {records.length > 0 && <CommandGroup heading="Customers, deals and quotes">
                {records.map((record) => (
                  <CommandItem key={record.key} value={`${typed} ${record.key}`} onSelect={() => go(record.href)}>
                    <record.icon className="size-4" /><span className="truncate">{record.label}</span><span className="ml-auto shrink-0 text-[11px] text-muted-foreground">{record.detail}</span>
                  </CommandItem>
                ))}
              </CommandGroup>}
              {/* Adding leads belongs to CRM & Sales: offered there only, to people who may. */}
              {canWriteLeads && workspaceId === "crm-sales" && !held && <CommandGroup heading="Quick actions">
                <CommandItem onSelect={() => { go("/leads?workspace=crm-sales&add=lead"); }}>
                  <Plus className="size-4" />Add new lead<CommandShortcut>N</CommandShortcut>
                </CommandItem>
                {canImportLeads && <CommandItem onSelect={() => { go("/leads?workspace=crm-sales&add=import"); }}>
                  <FileSpreadsheet className="size-4" />Import leads
                </CommandItem>}
              </CommandGroup>}
              {/* The pages below are this workspace's own menu, with the permissions it checks. */}
              <CommandGroup heading="Quick access">
                {!held && <CommandItem onSelect={() => go(`/work?workspace=${workspaceId}`)}>
                  <NotebookPen className="size-4" />My notes
                </CommandItem>}
                {navSections.flatMap((section) => section.items).filter((item) => item.essential).slice(0, 4).map((item) => (
                  <CommandItem key={`quick:${item.href}`} onSelect={() => go(appendWorkspace(item.href, workspaceId))}>
                    <item.icon className="size-4" />{item.label}
                  </CommandItem>
                ))}
              </CommandGroup>
              {session.tenants.length > 0 && <CommandGroup heading="Switch company">
                {workspaceId !== "portfolio" && seesPortfolio(session.tenants) && <CommandItem onSelect={() => { setOpen(false); router.push(portfolioHome); }}><LayoutGrid className="size-4" />Portfolio · all companies</CommandItem>}
                {session.tenants.filter((item) => item.status === "active" && item.id !== session.tenant.id).map((item) => <CommandItem key={item.id} onSelect={() => { setOpen(false); switchTenant(item.id, businessHome, item.name).catch((error) => toast.error(message(error))); }}><Building2 className="size-4" />{item.name}</CommandItem>)}
              </CommandGroup>}
              {navSections.map((section) => (
                <CommandGroup key={section.title} heading={section.title}>
                  {section.items.map((item) => (
                    <CommandItem
                      key={`${item.href}:${item.label}`}
                      onSelect={() => {
                        setOpen(false);
                        router.push(appendWorkspace(item.href, workspaceId));
                      }}
                    >
                      <item.icon className="size-4" />
                      {item.label}
                    </CommandItem>
                  ))}
                </CommandGroup>
              ))}
              {/* Other workspaces after this one; the workspace's name is part of each entry, so typing it finds them. */}
              {elsewhere.map((space) => (
                <CommandGroup key={space.id} heading={space.name}>
                  {space.items.map((item) => (
                    <CommandItem key={`${space.id}:${item.href}:${item.label}`} value={`${item.label} · ${space.name}`} onSelect={() => go(appendWorkspace(item.href, space.id as WorkspaceId))}>
                      <item.icon className="size-4" />
                      {item.label}<span className="ml-auto text-[11px] text-muted-foreground">{space.name}</span>
                    </CommandItem>
                  ))}
                </CommandGroup>
              ))}
              <CommandGroup heading="Help">
                <CommandItem onSelect={() => { setOpen(false); setShortcutsOpen(true); }}>
                  <Keyboard className="size-4" />Keyboard shortcuts<CommandShortcut>?</CommandShortcut>
                </CommandItem>
              </CommandGroup>
            </CommandList>
          </Command>
        </DialogContent>
      </Dialog>
      <KeyboardShortcutsDialog open={shortcutsOpen} onOpenChange={setShortcutsOpen} />
    </>
  );
}

const shortcuts = [
  { keys: ["⌘", "K"], description: "Open command palette" },
  { keys: ["/"], description: "Open command palette" },
  { keys: ["?"], description: "Show keyboard shortcuts" },
  { keys: ["N"], description: "Add new lead (on Leads page)" },
] as const;

function KeyboardShortcutsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (v: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-sm">
        <DialogTitle className="flex items-center gap-2 text-sm font-semibold"><Keyboard className="size-4" /> Keyboard shortcuts</DialogTitle>
        <div className="mt-2 space-y-1">
          {shortcuts.map(({ keys, description }) => (
            <div key={description} className="flex items-center justify-between py-1.5">
              <span className="text-[13px] text-muted-foreground">{description}</span>
              <span className="flex items-center gap-1">
                {keys.map((k) => (
                  <kbd key={k} className="inline-flex min-w-[24px] items-center justify-center rounded border border-border bg-surface-2 px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">{k}</kbd>
                ))}
              </span>
            </div>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
