"use client";

import { Camera } from "lucide-react";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { VariablePicker } from "./variable-picker";
import { resolveVariables } from "./constants";

export function InstagramEditor({
  body,
  onChange,
}: {
  body: string;
  onChange: (body: string) => void;
}) {
  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-border bg-surface-2 px-4 py-3">
        <div className="flex items-center gap-2">
          <Camera className="size-4 text-accent" />
          <div>
            <p className="text-xs font-medium text-foreground">Instagram Direct Messages</p>
            <p className="text-[11px] text-muted-foreground">
              Instagram does not have a formal template approval process like WhatsApp.
              These are reusable message drafts for your team to use in conversations.
            </p>
          </div>
        </div>
      </div>

      <div>
        <div className="flex items-center justify-between">
          <Label>Message Content *</Label>
          <VariablePicker onInsert={(v) => onChange(body + v)} />
        </div>
        <Textarea
          value={body}
          onChange={(e) => onChange(e.target.value)}
          rows={6}
          maxLength={1000}
          placeholder="Hi {{contact.first_name}}, thanks for reaching out on Instagram..."
          className="mt-1 text-sm"
        />
        <span className={`text-[10px] ${body.length > 900 ? "text-warning" : "text-muted-foreground"}`}>
          {body.length}/1000
        </span>
      </div>

      {/* Instagram preview */}
      <div>
        <Label>Preview</Label>
        <div className="mx-auto mt-2 w-[320px] rounded-lg border border-border bg-white dark:bg-surface overflow-hidden">
          <div className="border-b border-border px-3 py-2 flex items-center gap-2">
            <div className="size-7 rounded-full bg-gradient-to-br from-purple-500 via-pink-500 to-orange-400" />
            <span className="text-xs font-medium">your_business</span>
          </div>
          <div className="p-3">
            <div className="ml-0 mr-12 rounded-2xl bg-surface-2 px-3 py-2">
              <p className="whitespace-pre-wrap text-[13px] leading-5 text-foreground">
                {resolveVariables(body) || <span className="italic text-muted-foreground">Type your message...</span>}
              </p>
            </div>
            <p className="mt-1 text-[10px] text-muted-foreground">Just now</p>
          </div>
        </div>
      </div>
    </div>
  );
}
