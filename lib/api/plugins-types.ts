/** Business Management → Plugins and the routes each workspace switches on (backend plugins/). */

export type PluginAvailability = "available" | "needs_approval" | "coming_next" | "later";
export type Health = "connected" | "needs_attention" | "disconnected";
export type OwnerRule = "crm_rule" | "fixed" | "round_robin" | "by_field";
export type RepeatMode = "open_lead" | "new_lead";

export interface PluginMethod { method: string; available: boolean; reason: string | null }
export interface PluginField { key: string; label: string; kind: "text" | "secret" | "origins" | "email"; required: boolean; help: string; placeholder: string }

export interface Plugin {
  key: string;
  name: string;
  category: string;
  summary: string;
  plugAndPlay: string;
  india: boolean;
  availability: PluginAvailability;
  availabilityNote: string;
  methods: PluginMethod[];
  workspaces: string[];
  singleRoute: boolean;
  repeatDefault: RepeatMode;
  fields: PluginField[];
  steps: string[];
  note: string;
  docsUrl: string | null;
  /** Connected on this other page of Janus (a person's own calendar), "" when it is here. */
  page: string;
  connections: number;
}

export interface PluginCategory { name: string; plugins: Plugin[] }

export interface PluginEndpoint {
  sourceId: string;
  kind: string;
  preset: string;
  ingestUrl: string | null;
  /** header | url_token | hmac | signed | google_key | api_key | origin | upload | provider */
  auth: string;
  headerName: string | null;
  allowedOrigins: string[];
  /** The provider makes the signing key, pasted into Janus; whether that was done. */
  keyFromProvider: boolean;
  keySaved: boolean;
}

export interface RouteBrief { id: string; crmId: string | null; crmName: string; enabled: boolean }

export interface PluginConnection {
  id: string;
  plugin: string;
  pluginName: string;
  category: string;
  label: string;
  status: Health;
  health: Health;
  healthReason: string;
  lastEventAt: string | null;
  lastError: string | null;
  lastErrorAt: string | null;
  tokenExpiresAt: string | null;
  createdAt: string;
  endpoint: PluginEndpoint | null;
  numberId: string | null;
  singleRoute: boolean;
  routes: RouteBrief[];
  received7d: number;
  failed7d: number;
  leads: number;
}

export interface PluginConnectionSecret extends PluginConnection {
  secret: string | null;
  secretKind: "token" | "signing_secret" | "api_key" | null;
  callbackUrl: string | null;
}

export interface AlertSettings { events: string[]; choices: { id: string; label: string }[] }

export interface SyncEvent {
  id: string;
  receivedAt: string;
  status: "pending" | "processed" | "failed";
  result: string | null;
  summary: string;
  reason: string | null;
  leadId: string | null;
  customerId: string | null;
  crmId: string | null;
  crmName: string | null;
  retryable: boolean;
}

export interface TestResult { ok: boolean; checks: { name: string; ok: boolean; detail: string }[]; testEventId: string | null }

export interface OwnerRules { userId?: number | null; members?: number[]; field?: string | null; rules?: { value: string; userId: number }[] }
export interface FieldMap { rawField: string; mapsTo: string }
export interface FilterRule { field: string; values: string[] }

export interface PluginRoute {
  id: string;
  connectionId: string;
  plugin: string;
  pluginName: string;
  connectionLabel: string;
  connectionHealth: Health;
  workspace: string;
  crmId: string | null;
  crmName: string;
  enabled: boolean;
  stage: string | null;
  ownerRule: OwnerRule;
  ownerRules: OwnerRules;
  sourceLabel: string;
  fieldMapping: FieldMap[] | null;
  endpointMapping: FieldMap[];
  filter: FilterRule[];
  repeatMode: RepeatMode;
  singleRoute: boolean;
  leads: number;
  lastEventAt: string | null;
}

/** A marketplace account's ways in and how its leads are arriving (backend plugins/marketplaces/). */
export interface MarketplaceDetails {
  connectionId: string;
  plugin: string;
  push: boolean;
  email: boolean;
  pull: boolean;
  guided: boolean;
  /** The full private URL: only right after connecting or making a new one. */
  intakeUrl: string | null;
  intakeHint: string | null;
  guidedEmail: { subject: string; body: string } | null;
  keyHint: string | null;
  pollEnabled: boolean;
  lastCallAt: string | null;
  lastOkAt: string | null;
  nextAt: string | null;
  blockedUntil: string | null;
  problem: string | null;
  backfillFrom: string | null;
  reachedAt: string | null;
  backfillPercent: number | null;
  keyAliveUntil: string | null;
  pulled: number;
  pullOnly: number;
  pushed: number;
  pushedAt: string | null;
  emails: number;
  emailedAt: string | null;
  unmapped: number;
  maxBackfillDays: number | null;
  warnings: string[];
}

export interface MarketplaceConnected extends PluginConnectionSecret { marketplace: MarketplaceDetails }

/** A source switched on in a CRM, readable by anyone in CRM & Sales (GET /plugins/routes/summary). */
export interface RouteSummary {
  id: string;
  connectionId: string;
  plugin: string;
  pluginName: string;
  category: string;
  connectionLabel: string;
  connectionHealth: Health;
  healthReason: string;
  crmId: string | null;
  crmName: string;
  stage: string | null;
  ownerRule: OwnerRule;
  ownerNames: string[];
  ownerField: string | null;
  fallbackName: string | null;
  singleRoute: boolean;
  leads: number;
  received7d: number;
  lastEventAt: string | null;
}
