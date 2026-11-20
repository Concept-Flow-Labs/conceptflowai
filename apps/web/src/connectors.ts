import type { Capabilities } from "./api";
import { isObject, type JsonSchema } from "./functionSchemas";

export interface ConnectorOperation {
  operation_id: string;
  provider: string;
  version: number;
  label: string;
  description: string;
  effect: "read" | "write";
  input_schema: JsonSchema;
  output_schema: JsonSchema;
  result_pointer: string;
  implementation_state: "contract" | "implemented";
  auth_modes: string[];
  oauth_scopes: string[];
  scope_alternatives: string[][];
  resource_fields: string[];
  docs_url: string;
  pagination_notes: string;
  replay_notes: string;
  limits: {
    max_page_items: number;
    max_response_bytes: number;
    timeout_seconds: number;
    max_requests: number;
  };
}
export interface ConnectorCatalog {
  format: string;
  version: number;
  providers: {
    id: string;
    label: string;
    description: string;
    docs_url: string;
    setup_notes: string;
  }[];
  operations: ConnectorOperation[];
}
export interface ConnectorPolicy {
  id: string;
  label: string;
  provider: string;
  policy_hash?: string;
  auth_mode: string;
  base_url: string;
  allowed_operations: string[];
  allowed_resource_ids: Record<string, string[]>;
  allowed_fields: Record<string, string[]>;
  scopes: string[];
  daily_request_limit: number;
  max_requests: number;
  grant_max_days: number;
}
export interface ConnectorConnection {
  id: string;
  workspace_id: string;
  owner_user_id: string;
  name: string;
  provider: string;
  policy_id: string;
  policy_hash: string;
  permissions: Record<string, unknown>;
  scope_hash: string;
  credential_source: "operator" | "oauth";
  credential_version: number;
  state: string;
  state_version: number;
  expires_at: string;
  authorized_at: string | null;
  error_code: string | null;
}
export interface ConnectorEffect {
  id: string;
  connection_id: string;
  run_id: string;
  node_id: string;
  operation_id: string;
  operation_version: number;
  arguments: Record<string, unknown>;
  output_schema: JsonSchema;
  result_pointer: string;
  connection_version: number;
  scope_hash: string;
  policy_hash: string;
  catalog_hash: string;
  request_hash: string;
  state: string;
  state_version: number;
  expires_at: string;
  approved_at: string | null;
  error_code: string | null;
}
export function connectorsEnabled(capabilities: Capabilities): boolean {
  return (
    "connectors" in capabilities.features &&
    capabilities.features.connectors === true
  );
}
export const connectorBase = (workspace: string) =>
  `/api/v1/workspaces/${workspace}/connector-connections`;
export const connectorReviewKey = (value: ConnectorConnection) =>
  `${value.id}:${value.state_version}:${value.scope_hash}`;
export const effectReviewKey = (value: ConnectorEffect) =>
  `${value.id}:${value.state_version}:${value.request_hash}`;
export const effectPending = (value: ConnectorEffect) =>
  value.state === "WAITING_APPROVAL";
export function connectorGrantCommand(
  connection: ConnectorConnection,
  action: "activate" | "pause" | "revoke",
  reviewed: string,
  now = Date.now(),
) {
  if (
    action === "activate" &&
    (reviewed !== connectorReviewKey(connection) ||
      !["DRAFT", "PAUSED"].includes(connection.state) ||
      !(Date.parse(connection.expires_at) > now))
  )
    throw new Error(
      "Review the current unexpired account scope before activation.",
    );
  return {
    expected_version: connection.state_version,
    scope_hash: connection.scope_hash,
  };
}
export function connectorEffectCommand(
  effect: ConnectorEffect,
  action: "approve" | "deny",
  reviewed: string,
  now = Date.now(),
) {
  if (
    !effectPending(effect) ||
    (action === "approve" &&
      (reviewed !== effectReviewKey(effect) ||
        !(Date.parse(effect.expires_at) > now)))
  )
    throw new Error(
      "Review the current unexpired external request before approval.",
    );
  return {
    expected_version: effect.state_version,
    request_hash: effect.request_hash,
  };
}
export function connectorUsable(
  value: ConnectorConnection,
  provider: string,
  now = Date.now(),
): boolean {
  return (
    value.provider === provider &&
    value.state === "ACTIVE" &&
    Date.parse(value.expires_at) > now
  );
}
/** Public operation maps may be broad; authored contracts are always closed. */
export function connectorInputSchema(schema: JsonSchema): JsonSchema {
  if (!schema.type)
    return {
      type: "object",
      properties: {},
      required: [],
      additionalProperties: false,
    };
  const value = structuredClone(schema);
  if (value.type === "object") {
    value.additionalProperties = false;
    value.properties = Object.fromEntries(
      Object.entries(isObject(value.properties) ? value.properties : {}).map(
        ([key, child]) => [key, connectorInputSchema(child as JsonSchema)],
      ),
    );
    value.required ??= [];
  } else if (value.type === "array" && isObject(value.items))
    value.items = connectorInputSchema(value.items as JsonSchema);
  return value;
}
export function connectorScope(
  value: ConnectorPolicy | ConnectorConnection,
): Record<string, unknown> {
  if ("permissions" in value) return value.permissions;
  return {
    origin: value.base_url,
    operations: value.allowed_operations,
    resources: value.allowed_resource_ids,
    fields: value.allowed_fields,
    scopes: value.scopes,
    daily_request_limit: value.daily_request_limit,
    max_requests: value.max_requests,
    grant_max_days: value.grant_max_days,
  };
}
