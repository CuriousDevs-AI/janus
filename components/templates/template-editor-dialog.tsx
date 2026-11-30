"use client";

import { useEffect, useState } from "react";
import {
  Mail,
  MessageCircle,
  Camera,
  ArrowLeft,
  ArrowRight,
  Save,
  Eye,
  Check,
  AlertTriangle,
} from "lucide-react";
import { toast } from "sonner";
import { api, message } from "@/lib/api/client";
import type { MessageTemplate, TemplateChannel, WhatsAppComponents } from "@/lib/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { WhatsAppEditor } from "./whatsapp-editor";
import { EmailEditor } from "./email-editor";
import { InstagramEditor } from "./instagram-editor";
import { WhatsAppPreview } from "./whatsapp-preview";
import { EmailPreview } from "./email-preview";
import { CHANNELS, channelCategories, STATUS_CONFIG } from "./constants";

type Step = "channel" | "info" | "editor" | "preview";

const STEPS: Step[] = ["channel", "info", "editor", "preview"];

function emptyComponents(): WhatsAppComponents {
  return { header: { type: "none", text: "" }, body: "", footer: "", buttons: [] };
}

interface TemplateForm {
  name: string;
  channel: TemplateChannel;
  category: string;
  language: string;
  description: string;
  tags: string[];
  subject: string;
  preheader: string;
  senderName: string;
  senderEmail: string;
  replyTo: string;
  bodyHtml: string;
  bodyText: string;
  components: WhatsAppComponents;
  variables: string[];
  status: string;
}

function formFromTemplate(t: MessageTemplate): TemplateForm {
  return {
    name: t.name,
    channel: t.channel,
    category: t.category || "",
    language: t.language,
    description: t.description,
    tags: t.tags,
    subject: t.subject,
    preheader: t.preheader,
    senderName: t.senderName,
    senderEmail: t.senderEmail,
    replyTo: t.replyTo,
    bodyHtml: t.bodyHtml,
    bodyText: t.bodyText,
    components: t.components ?? emptyComponents(),
    variables: t.variables,
    status: t.status,
  };
}

function emptyForm(): TemplateForm {
  return {
    name: "",
    channel: "email",
    category: "",
    language: "en",
    description: "",
    tags: [],
    subject: "",
    preheader: "",
    senderName: "",
    senderEmail: "",
    replyTo: "",
    bodyHtml: "",
    bodyText: "",
    components: emptyComponents(),
    variables: [],
    status: "draft",
  };
}

function extractVariables(form: TemplateForm): string[] {
  const texts = [form.subject, form.bodyHtml, form.bodyText, form.components.body];
  const all = new Set<string>();
  for (const t of texts) {
    for (const m of t.matchAll(/\{\{([^}]+)\}\}/g)) {
      all.add(m[1].trim());
    }
  }
  return [...all];
}

export function TemplateEditorDialog({
  open,
  template,
  onClose,
  onSaved,
  channels = CHANNELS,
}: {
  open: boolean;
  template?: MessageTemplate | null;
  /** The channels a new template may use (Templates passes those open now). */
  channels?: typeof CHANNELS;
  onClose: () => void;
  onSaved: () => void;
}) {
  const isEdit = !!template;
  const [step, setStep] = useState<Step>(isEdit ? "editor" : "channel");
  const [form, setForm] = useState<TemplateForm>(template ? formFromTemplate(template) : emptyForm());
  const [busy, setBusy] = useState(false);
  const [validationErrors, setValidationErrors] = useState<string[]>([]);

  useEffect(() => {
    if (open) {
      setStep(template ? "editor" : "channel");
      setForm(template ? formFromTemplate(template) : emptyForm());
      setValidationErrors([]);
      setBusy(false);
    }
  }, [open, template]);

  function update<K extends keyof TemplateForm>(key: K, value: TemplateForm[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  function canNext(): boolean {
    if (step === "channel") return true;
    if (step === "info") return !!form.name.trim();
    if (step === "editor") {
      if (form.channel === "whatsapp") return !!form.components.body.trim();
      if (form.channel === "email") return !!form.subject.trim() && !!form.bodyHtml.trim();
      return !!form.bodyHtml.trim();
    }
    return true;
  }

  function next() {
    const idx = STEPS.indexOf(step);
    if (idx < STEPS.length - 1) setStep(STEPS[idx + 1]);
  }

  function prev() {
    const idx = STEPS.indexOf(step);
    if (isEdit && step === "editor") { onClose(); return; }
    if (isEdit && step === "preview") { setStep("editor"); return; }
    if (idx > 0) setStep(STEPS[idx - 1]);
    else onClose();
  }

  async function validate() {
    try {
      const payload: Record<string, unknown> = {
        name: form.name,
        channel: form.channel,
        category: form.category || null,
        language: form.language,
        subject: form.subject,
        bodyHtml: form.bodyHtml,
      };
      if (form.channel === "whatsapp") {
        payload.components = form.components;
      }
      const res = await api("/templates/validate", {
        method: "POST",
        body: JSON.stringify(payload),
      }).then((r) => r as { valid: boolean; errors: string[]; warnings: string[] });
      setValidationErrors(res.errors);
      if (res.valid) toast.success("Template is valid");
      else toast.error(`${res.errors.length} validation error(s)`);
    } catch (e) {
      toast.error(message(e));
    }
  }

  async function save(status: string = form.status) {
    setBusy(true);
    try {
      const vars = extractVariables(form);
      const body: Record<string, unknown> = {
        name: form.name.trim(),
        channel: form.channel,
        category: form.category || null,
        language: form.language,
        description: form.description,
        tags: form.tags,
        variables: vars,
        status,
      };

      if (form.channel === "email") {
        body.subject = form.subject;
        body.preheader = form.preheader;
        body.senderName = form.senderName;
        body.senderEmail = form.senderEmail;
        body.replyTo = form.replyTo;
        body.bodyHtml = form.bodyHtml;
        body.bodyText = form.bodyText;
      } else if (form.channel === "whatsapp") {
        body.components = form.components;
      } else {
        body.bodyHtml = form.bodyHtml;
      }

      if (isEdit) {
        const { channel: _, ...updateBody } = body;
        await api(`/templates/${template!.id}`, { method: "PATCH", body: JSON.stringify(updateBody) });
        toast.success("Template updated");
      } else {
        await api("/templates", { method: "POST", body: JSON.stringify(body) });
        toast.success("Template created");
      }
      onSaved();
      onClose();
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  }

  const stepIndex = STEPS.indexOf(step);

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="sm:max-w-4xl max-h-[90vh] overflow-hidden flex flex-col">
        <DialogHeader>
          <DialogTitle>{isEdit ? "Edit Template" : "Create Template"}</DialogTitle>
          {/* Step indicator */}
          {!isEdit && (
            <div className="flex items-center gap-1.5 pt-2">
              {STEPS.map((s, i) => (
                <div key={s} className="flex items-center gap-1.5">
                  <button
                    className={`flex size-6 items-center justify-center rounded-sm text-[11px] font-medium transition-colors ${
                      i <= stepIndex ? "bg-accent text-white" : "bg-surface-2 text-muted-foreground"
                    }`}
                    onClick={() => i <= stepIndex && setStep(s)}
                  >
                    {i < stepIndex ? <Check className="size-3.5" /> : i + 1}
                  </button>
                  <span className={`text-[11px] ${i <= stepIndex ? "text-foreground font-medium" : "text-muted-foreground"}`}>
                    {s === "channel" ? "Channel" : s === "info" ? "Details" : s === "editor" ? "Content" : "Preview"}
                  </span>
                  {i < STEPS.length - 1 && <div className="mx-1 h-px w-6 bg-border" />}
                </div>
              ))}
            </div>
          )}
        </DialogHeader>

        <div className="flex-1 overflow-auto py-2">
          {/* Step: Channel selection */}
          {step === "channel" && (
            <div className="grid gap-3 sm:grid-cols-3">
              {channels.map((ch) => (
                <button
                  key={ch.value}
                  className={`flex flex-col items-start gap-2 rounded-lg border p-4 text-left transition-colors ${
                    form.channel === ch.value
                      ? "border-accent bg-accent/5"
                      : "border-border hover:border-accent/40 hover:bg-surface-2"
                  }`}
                  onClick={() => { update("channel", ch.value); update("category", ""); }}
                >
                  <div className="flex items-center gap-2">
                    {ch.value === "email" && <Mail className="size-5 text-accent" />}
                    {ch.value === "whatsapp" && <MessageCircle className="size-5 text-[#25d366]" />}
                    {ch.value === "instagram" && <Camera className="size-5 text-[#e4405f]" />}
                    <span className="font-medium text-foreground">{ch.label}</span>
                  </div>
                  <p className="text-xs text-muted-foreground leading-relaxed">{ch.description}</p>
                  {form.channel === ch.value && (
                    <Badge variant="success" className="text-[10px]">Selected</Badge>
                  )}
                </button>
              ))}
            </div>
          )}

          {/* Step: Template info */}
          {step === "info" && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <Label>Template Name *</Label>
                  <Input
                    value={form.name}
                    onChange={(e) => update("name", e.target.value)}
                    placeholder={
                      form.channel === "whatsapp"
                        ? "e.g. order_confirmation_v1"
                        : "e.g. Sales Follow-up"
                    }
                    maxLength={200}
                  />
                  {form.channel === "whatsapp" && (
                    <p className="mt-1 text-[10px] text-muted-foreground">
                      WhatsApp names: lowercase, numbers, underscores only
                    </p>
                  )}
                </div>
                <div>
                  <Label>Category</Label>
                  <Select value={form.category} onValueChange={(v) => update("category", v)}>
                    <SelectTrigger><SelectValue placeholder="Select category" /></SelectTrigger>
                    <SelectContent>
                      {channelCategories(form.channel).map((c) => (
                        <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              <div>
                <Label>Description</Label>
                <Textarea
                  value={form.description}
                  onChange={(e) => update("description", e.target.value)}
                  placeholder="What is this template for?"
                  rows={2}
                  maxLength={1000}
                />
              </div>
            </div>
          )}

          {/* Step: Editor */}
          {step === "editor" && (
            <div>
              {form.channel === "whatsapp" && (
                <WhatsAppEditor
                  components={form.components}
                  category={form.category}
                  language={form.language}
                  onChange={(c) => update("components", c)}
                  onCategoryChange={(c) => update("category", c)}
                  onLanguageChange={(l) => update("language", l)}
                />
              )}
              {form.channel === "email" && (
                <EmailEditor
                  data={{
                    subject: form.subject,
                    preheader: form.preheader,
                    senderName: form.senderName,
                    senderEmail: form.senderEmail,
                    replyTo: form.replyTo,
                    bodyHtml: form.bodyHtml,
                    bodyText: form.bodyText,
                  }}
                  category={form.category}
                  onChange={(d) =>
                    setForm((f) => ({
                      ...f,
                      subject: d.subject,
                      preheader: d.preheader,
                      senderName: d.senderName,
                      senderEmail: d.senderEmail,
                      replyTo: d.replyTo,
                      bodyHtml: d.bodyHtml,
                      bodyText: d.bodyText,
                    }))
                  }
                />
              )}
              {form.channel === "instagram" && (
                <InstagramEditor
                  body={form.bodyHtml}
                  onChange={(body) => update("bodyHtml", body)}
                />
              )}
            </div>
          )}

          {/* Step: Preview */}
          {step === "preview" && (
            <div className="space-y-4">
              {/* Summary */}
              <div className="rounded-lg border border-border bg-surface-2 p-4">
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 text-xs">
                  <div>
                    <span className="text-muted-foreground">Channel</span>
                    <p className="font-medium text-foreground capitalize">{form.channel}</p>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Category</span>
                    <p className="font-medium text-foreground">{form.category || "—"}</p>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Language</span>
                    <p className="font-medium text-foreground">{form.language}</p>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Variables</span>
                    <p className="font-medium text-foreground">{extractVariables(form).length}</p>
                  </div>
                </div>
              </div>

              {/* Variables used */}
              {extractVariables(form).length > 0 && (
                <div>
                  <span className="text-xs font-medium text-muted-foreground">Variables used:</span>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {extractVariables(form).map((v) => (
                      <span key={v} className="rounded bg-accent/10 px-1.5 py-0.5 font-mono text-[10px] text-accent">
                        {`{{${v}}}`}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {/* Validation errors */}
              {validationErrors.length > 0 && (
                <div className="rounded-lg border border-danger/30 bg-danger/5 p-3">
                  <div className="flex items-center gap-1.5 text-xs font-medium text-danger">
                    <AlertTriangle className="size-3.5" /> Validation Errors
                  </div>
                  <ul className="mt-1.5 space-y-0.5 text-xs text-danger/80">
                    {validationErrors.map((e, i) => <li key={i}>• {e}</li>)}
                  </ul>
                </div>
              )}

              {/* Channel preview */}
              {form.channel === "whatsapp" && (
                <WhatsAppPreview components={form.components} />
              )}
              {form.channel === "email" && (
                <EmailPreview
                  subject={form.subject}
                  preheader={form.preheader}
                  bodyHtml={form.bodyHtml}
                  senderName={form.senderName}
                  senderEmail={form.senderEmail}
                />
              )}

              {/* WhatsApp approval notice */}
              {form.channel === "whatsapp" && (
                <div className="rounded-lg border border-warning/30 bg-warning/5 px-4 py-3">
                  <p className="text-xs font-medium text-warning">WhatsApp Template Approval</p>
                  <p className="mt-1 text-[11px] text-warning/80">
                    WhatsApp templates require Meta approval before they can be sent.
                    Connect your WhatsApp Business Account in Integrations to submit templates for review.
                    Until then, templates are saved locally as drafts.
                  </p>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer actions */}
        <div className="flex items-center justify-between border-t border-border pt-3">
          <Button variant="outline" size="sm" onClick={prev}>
            {!(isEdit && step === "editor") && stepIndex > 0 && <ArrowLeft className="mr-1 size-3.5" />}
            {(isEdit && step === "editor") || stepIndex === 0 ? "Cancel" : "Back"}
          </Button>
          <div className="flex items-center gap-2">
            {step === "preview" && (
              <Button variant="outline" size="sm" onClick={validate}>
                <Check className="mr-1 size-3.5" /> Validate
              </Button>
            )}
            {step === "editor" || step === "preview" ? (
              <>
                <Button variant="outline" size="sm" onClick={() => save("draft")} disabled={busy || !form.name.trim()}>
                  <Save className="mr-1 size-3.5" /> Save Draft
                </Button>
                {step === "editor" && (
                  <Button size="sm" onClick={next}>
                    <Eye className="mr-1 size-3.5" /> Preview
                  </Button>
                )}
                {step === "preview" && (
                  <Button
                    size="sm"
                    onClick={() => save(form.channel === "email" ? "active" : "draft")}
                    disabled={busy}
                  >
                    {busy ? "Saving..." : form.channel === "email" ? "Save & Activate" : "Save Template"}
                  </Button>
                )}
              </>
            ) : (
              <Button size="sm" onClick={next} disabled={!canNext()}>
                Next <ArrowRight className="ml-1 size-3.5" />
              </Button>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
