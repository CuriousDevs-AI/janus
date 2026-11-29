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
  connections: number;
}

export interface PluginCategory { name: string; plugins: Plugin[] }

export interface PluginEndpoint {
  sourceId: string;
  kind: string;
  preset: string;
  ingestUrl: string | null;
  /** header | url_token | hmac | google_key | api_key | origin | upload | provider */
  auth: string;
  headerName: string | null;
  allowedOrigins: string[];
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
