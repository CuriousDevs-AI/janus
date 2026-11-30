"use client";

import { PageHeader } from "@/components/shared/page-header";
import { CallTranscriptionSettings } from "@/components/calls/call-transcription-settings";

export default function CallSettingsPage() {
  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="Call Transcription"
        description="Janus fetches each call recording from your call provider, writes down what was said (Hindi, Hinglish or English, as spoken) and summarises it with your own AI key."
      />
      <div className="flex-1 overflow-y-auto px-4 py-2 sm:px-6">
        <CallTranscriptionSettings />
      </div>
    </div>
  );
}
