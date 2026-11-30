"use client";

import * as React from "react";
import { useApi } from "@/lib/api/use-api";
import type { KnowledgeSemantic } from "@/lib/api/knowledge-types";

/**
 * Knowledge settings: whether search understands meaning as well as words. It needs a key whose
 * provider gives embeddings (Gemini, Mistral, OpenAI, a custom server); Groq, Cerebras and
 * OpenRouter's free tier give none, so their keys keep word and typo search, which still works.
 */
export function SemanticNote() {
  const semantic = useApi<KnowledgeSemantic>("/knowledge/semantic");
  const data = semantic.data;
  if (!data) return null;
  if (!data.on) {
    return <p className="mt-1 text-xs text-muted-foreground">Search finds passages by their words and close spellings. Semantic search (by meaning) needs an embedding-capable key: {data.providers.join(", ")}. Groq, Cerebras and OpenRouter free keys don&apos;t offer embeddings.</p>;
  }
  const pending = Math.max(0, data.total - data.embedded);
  return <p className="mt-1 text-xs text-muted-foreground">
    Semantic search is on ({data.model}): {data.embedded} of {data.total} passage{data.total === 1 ? "" : "s"} ready to be found by meaning{pending > 0 && !data.failed ? ", the rest within a few minutes" : ""}.
    {data.failed > 0 && <span className="text-warning"> {data.failed} source{data.failed === 1 ? "" : "s"} could not be embedded{data.error ? `: ${data.error}` : ""}. Word search still finds them.</span>}
  </p>;
}
