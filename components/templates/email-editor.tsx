"use client";

import { useState } from "react";
import { Code2, Eye, Info } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { VariablePicker } from "./variable-picker";

interface EmailData {
  subject: string;
  preheader: string;
  senderName: string;
  senderEmail: string;
  replyTo: string;
  bodyHtml: string;
  bodyText: string;
}

export function EmailEditor({
  data,
  category,
  onChange,
}: {
  data: EmailData;
  category?: string | null;
  onChange: (d: EmailData) => void;
}) {
  const [mode, setMode] = useState<"visual" | "html">("visual");
  const isMarketing = category === "marketing" || category === "follow_up" || category === "welcome";

  function update(key: keyof EmailData, value: string) {
    onChange({ ...data, [key]: value });
  }

  return (
    <div className="space-y-4">
      {/* Subject & Preheader */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <Label>Subject *</Label>
          <div className="flex gap-1">
            <Input
              value={data.subject}
              onChange={(e) => update("subject", e.target.value)}
              placeholder="e.g. Following up on {{deal.name}}"
              maxLength={500}
            />
          </div>
          <span className="text-[10px] text-muted-foreground">{data.subject.length}/500</span>
        </div>
        <div>
          <Label>Preheader</Label>
          <Input
            value={data.preheader}
            onChange={(e) => update("preheader", e.target.value)}
            placeholder="Preview text in email client"
            maxLength={250}
          />
          <span className="text-[10px] text-muted-foreground">{data.preheader.length}/250</span>
        </div>
      </div>

      {/* Sender details */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div>
          <Label>Sender Name</Label>
          <Input
            value={data.senderName}
            onChange={(e) => update("senderName", e.target.value)}
            placeholder="Your Company"
          />
        </div>
        <div>
          <Label>Sender Email</Label>
          <Input
            value={data.senderEmail}
            onChange={(e) => update("senderEmail", e.target.value)}
            placeholder="sales@company.com"
            type="email"
          />
        </div>
        <div>
          <Label>Reply-to</Label>
          <Input
            value={data.replyTo}
            onChange={(e) => update("replyTo", e.target.value)}
            placeholder="Same as sender"
            type="email"
          />
        </div>
      </div>

      {/* Body editor */}
      <div>
        <div className="flex items-center justify-between">
          <Label>Body *</Label>
          <div className="flex items-center gap-1">
            <VariablePicker onInsert={(v) => update("bodyHtml", data.bodyHtml + v)} />
            <Button
              variant={mode === "html" ? "default" : "ghost"}
              size="sm"
              className="h-7 gap-1 text-xs"
              onClick={() => setMode(mode === "visual" ? "html" : "visual")}
            >
              {mode === "visual" ? <Code2 className="size-3" /> : <Eye className="size-3" />}
              {mode === "visual" ? "HTML" : "Visual"}
            </Button>
          </div>
        </div>
        <Textarea
          value={data.bodyHtml}
          onChange={(e) => update("bodyHtml", e.target.value)}
          rows={12}
          placeholder={mode === "html"
            ? "<p>Hi {{contact.first_name}},</p>\n<p>Thank you for your interest in...</p>"
            : "Hi {{contact.first_name}},\n\nThank you for your interest in..."
          }
          className={`mt-1 ${mode === "html" ? "font-mono text-xs" : "text-sm"}`}
        />
      </div>

      {/* Plain text alternative */}
      <div>
        <Label>Plain Text Alternative</Label>
        <Textarea
          value={data.bodyText}
          onChange={(e) => update("bodyText", e.target.value)}
          rows={4}
          placeholder="Plain text version for email clients that don't support HTML"
          className="text-sm"
        />
        {!data.bodyText && data.bodyHtml && (
          <p className="mt-1 text-[10px] text-warning flex items-center gap-1">
            <Info className="size-3 shrink-0" /> No plain text version. Some email clients will show a blank body.
          </p>
        )}
      </div>

      {/* Marketing compliance notice */}
      {isMarketing && (
        <div className="rounded-lg border border-border bg-surface-2 p-3 space-y-1.5">
          <p className="text-xs font-medium flex items-center gap-1.5">
            <Info className="size-3.5 text-info" /> Marketing email compliance
          </p>
          <ul className="text-[11px] text-muted-foreground space-y-0.5 ml-5 list-disc">
            <li>A one-click unsubscribe header (RFC 8058) is added automatically when sent.</li>
            <li>An unsubscribe link and your company address are appended to the footer.</li>
            <li>Recipients who unsubscribe are added to the suppression list.</li>
          </ul>
        </div>
      )}
    </div>
  );
}
