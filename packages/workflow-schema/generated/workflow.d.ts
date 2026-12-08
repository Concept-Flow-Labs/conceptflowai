// Generated from workflow.schema.json. Run pnpm generate:contracts.
interface Definitions {
  "identifier": string;
  "pointer": string;
  "binding": { "source": "literal"; "value": unknown } | { "source": "input"; "pointer": Definitions["pointer"]; "optional"?: true; "default"?: unknown } & ({ "optional"?: never } | { "optional": true; "default": unknown }) & ({ "default"?: never } | { "default": unknown; "optional": true }) | { "source": "node"; "node_id": Definitions["identifier"]; "pointer": Definitions["pointer"]; "optional"?: true; "default"?: unknown } & ({ "optional"?: never } | { "optional": true; "default": unknown }) & ({ "default"?: never } | { "default": unknown; "optional": true }) | { "source": "system"; "key": "run_id" | "scheduled_occurrence_time" } | { "source": "iteration"; "pointer": Definitions["pointer"] };
  "node": { "id": Definitions["identifier"]; "type": string; "type_version": string; "label": string; "inputs": { [key: string]: Definitions["binding"] }; "config": { [key: string]: unknown } };
  "edge": { "from": Definitions["identifier"]; "port": Definitions["identifier"]; "to": Definitions["identifier"] };
  "policy": { "execution_profile"?: "dag.v1"; "run_timeout_seconds": number; "max_parallel_steps": number; "max_attempts": number; "max_ai_tokens": number; "max_external_actions": number };
  "condition": { "op": "eq" | "ne" | "lt" | "lte" | "gt" | "gte" | "contains"; "left": Definitions["binding"]; "right": Definitions["binding"] } | { "op": "and" | "or"; "args": Array<Definitions["condition"]> } | { "op": "not"; "arg": Definitions["condition"] } | { "op": "exists"; "value": Definitions["binding"] };
}
export type WorkflowDefinition = { "graph_schema_version": "1.0"; "workflow_id": Definitions["identifier"]; "revision": number; "name": string; "description": string; "entry_node_id": Definitions["identifier"]; "input_schema": { [key: string]: unknown }; "nodes": Array<Definitions["node"]>; "edges": Array<Definitions["edge"]>; "connection_bindings": { [key: string]: string }; "policy": Definitions["policy"]; "outputs": { [key: string]: Definitions["binding"] }; "ui"?: { [key: string]: unknown } };
export interface ContractValidation {valid: boolean; issues: ReadonlyArray<{code: string; path: string; message: string}>}
export declare function validateWorkflow(document: unknown): ContractValidation;
export declare function isSchemaAssignable(source: unknown, target: unknown): boolean;
