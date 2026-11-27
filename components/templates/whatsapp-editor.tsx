"use client";

import { Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { WhatsAppComponents, WhatsAppButton } from "@/lib/api/types";
import { VariablePicker } from "./variable-picker";
import { WHATSAPP_CATEGORIES } from "./constants";

function insertAtCursor(text: string, insertion: string): string {
  return text + insertion;
}

export function WhatsAppEditor({
  components,
  category,
  language,
  onChange,
  onCategoryChange,
  onLanguageChange,
}: {
  components: WhatsAppComponents;
  category: string;
  language: string;
  onChange: (c: WhatsAppComponents) => void;
  onCategoryChange: (c: string) => void;
  onLanguageChange: (l: string) => void;
}) {
  const bodyLen = components.body.length;
  const headerLen = components.header?.text?.length ?? 0;
  const footerLen = components.footer?.length ?? 0;

  function updateHeader(updates: Partial<NonNullable<WhatsAppComponents["header"]>>) {
    const header = components.header ?? { type: "none" as const };
    onChange({ ...components, header: { ...header, ...updates } });
  }

  function addButton(type: WhatsAppButton["type"]) {
    if (components.buttons.length >= 10) return;
    onChange({
      ...components,
      buttons: [...components.buttons, { type, text: "", url: "", phone_number: "" }],
    });
  }

  function updateButton(index: number, updates: Partial<WhatsAppButton>) {
    const buttons = components.buttons.map((b, i) => (i === index ? { ...b, ...updates } : b));
    onChange({ ...components, buttons });
  }

  function removeButton(index: number) {
    onChange({ ...components, buttons: components.buttons.filter((_, i) => i !== index) });
  }

  return (
    <div className="space-y-4">
      {/* Category and Language */}
      <div className="grid grid-cols-2 gap-3">
        <div>
          <Label>Category *</Label>
          <Select value={category} onValueChange={onCategoryChange}>
            <SelectTrigger><SelectValue placeholder="Select category" /></SelectTrigger>
            <SelectContent>
              {WHATSAPP_CATEGORIES.map((c) => (
                <SelectItem key={c.value} value={c.value}>
                  <div>
                    <span className="text-sm">{c.label}</span>
                    <span className="ml-2 text-[10px] text-muted-foreground">{c.description}</span>
                  </div>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div>
          <Label>Language *</Label>
          <Select value={language} onValueChange={onLanguageChange}>
            <SelectTrigger><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="en">English</SelectItem>
              <SelectItem value="en_US">English (US)</SelectItem>
              <SelectItem value="hi">Hindi</SelectItem>
              <SelectItem value="es">Spanish</SelectItem>
              <SelectItem value="fr">French</SelectItem>
              <SelectItem value="de">German</SelectItem>
              <SelectItem value="pt_BR">Portuguese (BR)</SelectItem>
              <SelectItem value="ar">Arabic</SelectItem>
              <SelectItem value="ta">Tamil</SelectItem>
              <SelectItem value="te">Telugu</SelectItem>
              <SelectItem value="bn">Bengali</SelectItem>
              <SelectItem value="mr">Marathi</SelectItem>
              <SelectItem value="gu">Gujarati</SelectItem>
              <SelectItem value="kn">Kannada</SelectItem>
              <SelectItem value="ml">Malayalam</SelectItem>
              <SelectItem value="pa">Punjabi</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>

      {/* Header */}
      <div>
        <Label>Header (optional)</Label>
        <Select
          value={components.header?.type ?? "none"}
          onValueChange={(v) => updateHeader({ type: v as NonNullable<WhatsAppComponents["header"]>["type"], text: "" })}
        >
          <SelectTrigger><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="none">No header</SelectItem>
            <SelectItem value="text">Text</SelectItem>
            <SelectItem value="image">Image</SelectItem>
            <SelectItem value="video">Video</SelectItem>
            <SelectItem value="document">Document</SelectItem>
          </SelectContent>
        </Select>
        {components.header?.type === "text" && (
          <div className="mt-2">
            <Input
              value={components.header?.text || ""}
              onChange={(e) => updateHeader({ text: e.target.value })}
              placeholder="Header text"
              maxLength={60}
            />
            <span className="text-[10px] text-muted-foreground">{headerLen}/60</span>
          </div>
        )}
        {components.header?.type === "image" && (
          <div className="mt-2 flex h-20 items-center justify-center rounded-lg border border-dashed border-border bg-surface-2">
            <span className="text-xs text-muted-foreground">Image will be uploaded when WABA is connected</span>
          </div>
        )}
        {components.header?.type === "video" && (
          <div className="mt-2 flex h-20 items-center justify-center rounded-lg border border-dashed border-border bg-surface-2">
            <span className="text-xs text-muted-foreground">Video will be uploaded when WABA is connected</span>
          </div>
        )}
        {components.header?.type === "document" && (
          <div className="mt-2 flex h-20 items-center justify-center rounded-lg border border-dashed border-border bg-surface-2">
            <span className="text-xs text-muted-foreground">Document will be attached when WABA is connected</span>
          </div>
        )}
      </div>

      {/* Body */}
      <div>
        <div className="flex items-center justify-between">
          <Label>Body *</Label>
          <VariablePicker onInsert={(v) => onChange({ ...components, body: insertAtCursor(components.body, v) })} />
        </div>
        <Textarea
          value={components.body}
          onChange={(e) => onChange({ ...components, body: e.target.value })}
          rows={6}
          maxLength={1024}
          placeholder="Hello {{1}}, thank you for your interest in..."
          className="mt-1 font-mono text-sm"
        />
        <span className={`text-[10px] ${bodyLen > 900 ? "text-warning" : "text-muted-foreground"}`}>
          {bodyLen}/1024
        </span>
      </div>

      {/* Footer */}
      <div>
        <Label>Footer (optional)</Label>
        <Input
          value={components.footer}
          onChange={(e) => onChange({ ...components, footer: e.target.value })}
          placeholder="e.g. Reply STOP to unsubscribe"
          maxLength={60}
        />
        <span className="text-[10px] text-muted-foreground">{footerLen}/60</span>
      </div>

      {/* Buttons */}
      <div>
        <div className="flex items-center justify-between">
          <Label>Buttons (optional)</Label>
          {components.buttons.length < 10 && (
            <div className="flex gap-1">
              <Button variant="ghost" size="sm" className="h-6 text-[10px]" onClick={() => addButton("quick_reply")}>
                + Quick Reply
              </Button>
              <Button variant="ghost" size="sm" className="h-6 text-[10px]" onClick={() => addButton("url")}>
                + URL
              </Button>
              <Button variant="ghost" size="sm" className="h-6 text-[10px]" onClick={() => addButton("phone_number")}>
                + Phone
              </Button>
            </div>
          )}
        </div>
        {components.buttons.length > 0 && (
          <div className="mt-2 space-y-2">
            {components.buttons.map((btn, i) => (
              <div key={i} className="flex items-start gap-2 rounded-lg border border-border bg-surface-2 p-2.5">
                <div className="flex-1 space-y-1.5">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-accent/10 px-1.5 py-0.5 text-[10px] font-medium text-accent">
                      {btn.type === "quick_reply" ? "Quick Reply" : btn.type === "url" ? "URL" : "Phone"}
                    </span>
                    <Input
                      value={btn.text}
                      onChange={(e) => updateButton(i, { text: e.target.value })}
                      placeholder="Button text"
                      maxLength={25}
                      className="h-7 text-xs"
                    />
                  </div>
                  {btn.type === "url" && (
                    <Input
                      value={btn.url || ""}
                      onChange={(e) => updateButton(i, { url: e.target.value })}
                      placeholder="https://example.com/page"
                      className="h-7 text-xs"
                    />
                  )}
                  {btn.type === "phone_number" && (
                    <Input
                      value={btn.phone_number || ""}
                      onChange={(e) => updateButton(i, { phone_number: e.target.value })}
                      placeholder="+91 98765 43210"
                      className="h-7 text-xs"
                    />
                  )}
                </div>
                <Button variant="ghost" size="sm" className="size-7 p-0 shrink-0" onClick={() => removeButton(i)}>
                  <Trash2 className="size-3.5 text-danger" />
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
