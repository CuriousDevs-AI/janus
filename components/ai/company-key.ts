import type { AiProvider, KeyTarget } from "@/features/portfolio";

/** A saved company AI key, as /ai/credentials lists it (the key itself never leaves the server). */
export interface CompanyKey { provider: AiProvider; model: string; keyLastFour: string; baseUrl?: string | null; enabled: boolean; updatedAt?: string }

/** The company's own AI key, set up with the same dialog as the Portfolio's: from Settings → AI or
 * from Janus Intelligence's model box. */
export function companyKeyTarget(keys: CompanyKey[]): KeyTarget {
  return {
    path: "/ai/credentials",
    keys,
    description: "Janus sends the provider only the records behind each question, and answers only from them.",
    note: "The key is the company's. Chat suggestions, Janus Intelligence, Knowledge answers and workflows' AI steps all use it; the provider bills the key's account and Janus adds no charge.",
    ready: (name) => `${name} is ready for the whole company.`,
    optionId: (provider) => provider,
  };
}
