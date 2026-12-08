import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { fieldMappingSchema } from "@conceptflowai/workflow-schema/compatibility";
import manifests from "../../../packages/node-manifests/manifests.json";
import type { Patch } from "./api";
import {
  emptyObjectSchema,
  fieldMappingNodeType,
  isObject,
  jsonNode,
  schemaValid,
  schemaAtPointer,
  schemasCompatible,
  branchNode,
  conditionalNodeType,
  controlNode,
  jsonWorkflowNode,
  joinNodeType,
  mergeNodeType,
  valueNode,
  type JsonSchema,
} from "./functionSchemas";

export type GraphOperation = Patch["operations"][number];
export type WorkflowNode = WorkflowDefinition["nodes"][number];
export type Binding = WorkflowNode["inputs"][string];
const RETIRED_REPORT_NODE_TYPES = [
  "file.read_csv",
  "file.read_xlsx",
  "table.filter",
  "table.aggregate",
  "report.render_pdf",
  "artifact.output",
] as const;
export function hasFileSteps(
  definition: WorkflowDefinition | undefined,
): boolean {
  return !!definition?.nodes.some((node) =>
    RETIRED_REPORT_NODE_TYPES.some((type) => type === node.type),
  );
}
export const AUTHORABLE_NODE_TYPES = [
  "python.function",
  "connector.operation",
  "ai.analyze",
  fieldMappingNodeType,
  "logic.if",
  "logic.match",
  "logic.merge",
  joinNodeType,
] as const;
export {
  branchNode,
  conditionalNodeType,
  controlNode,
  fieldMappingNodeType,
  jsonNode,
  jsonWorkflowNode,
  joinNodeType,
  matchNodeType,
  mergeNodeType,
  valueNode,
} from "./functionSchemas";
export const aiNodeOutputTokens = 1024;
export type InstalledNodeType = (typeof AUTHORABLE_NODE_TYPES)[number];
export interface GraphPort {
  id: string;
  name: string;
  kind: "json" | "control";
  schema?: JsonSchema;
}

export function matchCases(
  node: WorkflowNode,
): { port: string; value: unknown }[] {
  return Array.isArray(node.config.cases)
    ? node.config.cases.flatMap((item) =>
        object(item) &&
        typeof item.port === "string" &&
        /^case_[A-Za-z0-9_-]{1,32}$/.test(item.port)
          ? [{ port: item.port, value: item.value }]
          : [],
      )
    : [];
}

export function branchRoutes(
  node: WorkflowNode,
): { id: string; name: string }[] {
  if (node.type === conditionalNodeType)
    return [
      { id: "true", name: "True" },
      { id: "false", name: "False" },
    ];
  return [
    ...matchCases(node).map(({ port, value }) => ({
      id: port,
      name: JSON.stringify(value) ?? port,
    })),
    { id: "default", name: "Default" },
  ];
}

export function valueSchema(node: WorkflowNode): unknown {
  if (node.type === fieldMappingNodeType)
    return fieldMappingSchema(node.config);
  if (node.type === joinNodeType)
    return manifests.nodes.find((entry) => entry.type === joinNodeType)
      ?.output_schema.properties.value;
  return node.type === mergeNodeType
    ? node.config.value_schema
    : node.config.output_schema;
}
export interface GraphIssue {
  code: string;
  message: string;
  nodeId?: string;
}
export interface GraphNodeData extends Record<string, unknown> {
  label: string;
  type: string;
  inputs: GraphPort[];
  outputs: GraphPort[];
  issues: GraphIssue[];
}
export interface GraphProjection {
  nodes: {
    id: string;
    position: { x: number; y: number };
    data: GraphNodeData;
  }[];
  edges: {
    id: string;
    source: string;
    target: string;
    port: string;
    label?: string;
    sourceHandle?: string;
    targetHandle?: string;
  }[];
  issues: GraphIssue[];
}

export class GraphError extends Error {
  constructor(
    public code: string,
    message: string,
  ) {
    super(message);
    this.name = "GraphError";
  }
}

const identifier = /^[A-Za-z][A-Za-z0-9_-]{0,99}$/;
const pointer = /^(?:\/(?:[^~/]|~[01])*)*$/;
function fail(code: string, message: string): never {
  throw new GraphError(code, message);
}
function object(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function validId(value: string): void {
  if (!identifier.test(value))
    fail("INVALID_ID", "Use a step ID starting with a letter.");
}
function installed(type: string): type is InstalledNodeType {
  return AUTHORABLE_NODE_TYPES.some((candidate) => candidate === type);
}
function installedVersion(type: string, version: unknown): boolean {
  return (
    installed(type) &&
    manifests.nodes.some(
      (entry) =>
        entry.type === type &&
        entry.type_version === version &&
        entry.enabled_for_execution,
    )
  );
}
function assertJson(
  value: unknown,
  depth = 0,
  parents = new Set<object>(),
): void {
  if (depth > 32)
    fail(
      "DOCUMENT_LIMIT_EXCEEDED",
      "Use settings with at most 32 nested levels.",
    );
  if (value === null || typeof value === "string" || typeof value === "boolean")
    return;
  if (typeof value === "number" && Number.isFinite(value)) return;
  if (typeof value !== "object" || parents.has(value))
    fail("INVALID_JSON", "Use finite JSON values without circular references.");
  const prototype = Object.getPrototypeOf(value);
  if (
    !Array.isArray(value) &&
    prototype !== Object.prototype &&
    prototype !== null
  )
    fail("INVALID_JSON", "Use plain JSON settings.");
  parents.add(value);
  for (const child of Array.isArray(value) ? value : Object.values(value))
    assertJson(child, depth + 1, parents);
  parents.delete(value);
}
function clone<T>(value: T): T {
  assertJson(value);
  if (new TextEncoder().encode(JSON.stringify(value)).length > 1_048_576)
    fail("DOCUMENT_LIMIT_EXCEEDED", "Keep the workflow within 1 MiB.");
  return structuredClone(value);
}
function stable(value: unknown): string {
  const ordered = (item: unknown): unknown =>
    Array.isArray(item)
      ? item.map(ordered)
      : object(item)
        ? Object.fromEntries(
            Object.keys(item)
              .sort()
              .map((key) => [key, ordered(item[key])]),
          )
        : item;
  return JSON.stringify(ordered(value));
}
function equal(left: unknown, right: unknown): boolean {
  return stable(left) === stable(right);
}
function node(definition: WorkflowDefinition, id: string): WorkflowNode {
  const result = definition.nodes.find((candidate) => candidate.id === id);
  if (!result) fail("UNKNOWN_NODE", "The selected step no longer exists.");
  return result;
}
function validBinding(value: unknown): value is Binding {
  if (!object(value)) return false;
  const keys = Object.keys(value).sort().join(",");
  const validPointer =
    typeof value.pointer === "string" &&
    value.pointer.length <= 1000 &&
    pointer.test(value.pointer);
  switch (value.source) {
    case "literal":
      return keys === "source,value";
    case "input":
    case "iteration":
      return keys === "pointer,source" && validPointer;
    case "node":
      return (
        keys === "node_id,pointer,source" &&
        typeof value.node_id === "string" &&
        identifier.test(value.node_id) &&
        validPointer
      );
    case "system":
      return (
        keys === "key,source" &&
        ["run_id", "scheduled_occurrence_time"].includes(String(value.key))
      );
    default:
      return false;
  }
}
function readNode(value: Record<string, unknown>): WorkflowNode {
  if (
    typeof value.id !== "string" ||
    !identifier.test(value.id) ||
    typeof value.type !== "string" ||
    !installed(value.type) ||
    !installedVersion(value.type, value.type_version) ||
    typeof value.label !== "string" ||
    !value.label ||
    value.label.length > 200 ||
    !object(value.config) ||
    !object(value.inputs) ||
    Object.entries(value.inputs).some(
      ([key, binding]) => !identifier.test(key) || !validBinding(binding),
    ) ||
    Object.keys(value).some(
      (key) =>
        !["id", "type", "type_version", "label", "config", "inputs"].includes(
          key,
        ),
    )
  )
    fail("INVALID_NODE", "Choose a supported step and its declared fields.");
  return clone(value) as unknown as WorkflowNode;
}
function reaches(
  definition: WorkflowDefinition,
  source: string,
  target: string,
  stop?: string,
): boolean {
  const pending = [source];
  const visited = new Set<string>();
  while (pending.length) {
    const current = pending.pop()!;
    if (current === stop) continue;
    if (current === target) return true;
    if (visited.has(current)) continue;
    visited.add(current);
    for (const edge of definition.edges)
      if (edge.from === current) pending.push(edge.to);
  }
  return false;
}
function edgeKey(edge: WorkflowDefinition["edges"][number]): string {
  return `${edge.from}:${edge.port}:${edge.to}`;
}
function connectionPorts(
  definition: WorkflowDefinition,
  source: string,
  target: string,
) {
  const from = node(definition, source),
    to = node(definition, target);
  if (jsonNode(from.type) && jsonNode(to.type)) {
    if (
      to.type !== fieldMappingNodeType &&
      !schemasCompatible(valueSchema(from), to.config.input_schema)
    )
      fail(
        "INCOMPATIBLE_PORTS",
        "The JSON output does not prove compatibility with the next input schema.",
      );
    return {
      source: "python.function" as const,
      target: "python.function" as const,
      output: "value",
      input: "value",
    };
  }

  fail("INCOMPATIBLE_PORTS", "Connect two compatible workflow steps.");
}

export function matchingFields(
  input: unknown,
  expected: unknown,
): { source: string; target: string }[] {
  if (
    !schemaValid(input) ||
    !schemaValid(expected) ||
    input.type !== "object" ||
    expected.type !== "object" ||
    !isObject(input.properties) ||
    !isObject(expected.properties)
  )
    return [];
  const selected: { source: string; target: string }[] = [];
  for (const [name, schema] of Object.entries(expected.properties)) {
    if (!Object.hasOwn(input.properties, name)) continue;
    if (!schemasCompatible(input.properties[name], schema)) return [];
    selected.push({ source: name, target: name });
  }
  return selected.length <= 100 &&
    schemasCompatible(
      fieldMappingSchema({ input_schema: input, fields: selected }),
      expected,
    )
    ? selected
    : [];
}
function checkConnection(
  definition: WorkflowDefinition,
  source: string,
  target: string,
  port = "success",
): void {
  const sourceNode = node(definition, source);
  const targetNode = node(definition, target);
  if (
    branchNode(sourceNode.type)
      ? !branchRoutes(sourceNode).some((route) => route.id === port)
      : port !== "success"
  )
    fail("INVALID_PORT", "Choose a valid route from this step.");
  if (source === target || reaches(definition, target, source))
    fail("CYCLE", "A connection cannot create a cycle.");
  if (
    definition.edges.some(
      (edge) =>
        edge.from === source && edge.to === target && edge.port === port,
    )
  )
    fail("EDGE_EXISTS", "These steps are already connected.");
  if (
    (branchNode(sourceNode.type) ||
      definition.policy.execution_profile !== "dag.v1") &&
    definition.edges.some((edge) => edge.from === source && edge.port === port)
  )
    fail(
      "MULTIPLE_OUTPUTS",
      branchNode(sourceNode.type)
        ? "Disconnect the route's existing connection first."
        : "Enable parallel paths or disconnect the step's existing connection.",
    );
  if (
    targetNode.type !== mergeNodeType &&
    targetNode.type !== joinNodeType &&
    definition.edges.some((edge) => edge.to === target)
  )
    fail("MULTIPLE_INPUTS", "Connect parallel paths through a Join.");
}

function validateMetadata(name?: string | null, description?: string | null) {
  if (name == null && description == null)
    fail("INVALID_METADATA", "Provide a workflow name or description.");
  if (name != null && (!name.trim() || name.length > 200))
    fail(
      "INVALID_METADATA",
      "Enter a workflow name between 1 and 200 characters.",
    );
  if (description != null && description.length > 2000)
    fail(
      "INVALID_METADATA",
      "Keep the workflow description within 2,000 characters.",
    );
}

export function blankWorkflow(
  id: string,
  name: string,
  description = "",
): WorkflowDefinition {
  validId(id);
  validateMetadata(name, description);
  return {
    graph_schema_version: "1.0",
    workflow_id: id,
    revision: 0,
    name: name.trim(),
    description,
    entry_node_id: "",
    input_schema: structuredClone(emptyObjectSchema),
    nodes: [],
    edges: [],
    connection_bindings: {},
    outputs: {},
    policy: {
      run_timeout_seconds: 1800,
      max_parallel_steps: 1,
      max_attempts: 3,
      max_ai_tokens: 0,
      max_external_actions: 0,
    },
  };
}

export function createNode(type: InstalledNodeType, id: string): WorkflowNode {
  validId(id);
  const manifest = manifests.nodes.find(
    (entry) =>
      entry.type === type &&
      entry.type_version === "1.0.0" &&
      entry.enabled_for_execution,
  );
  if (!manifest || !installed(type))
    fail("UNSUPPORTED_NODE", "Choose an installed step.");
  const configs: Record<InstalledNodeType, WorkflowNode["config"]> = {
    "logic.if": {},
    "logic.match": {},
    "logic.merge": {},
    [joinNodeType]: { trigger_rule: "all_success" },
    [fieldMappingNodeType]: {
      input_schema: structuredClone(emptyObjectSchema),
    },
    "python.function": {
      source: "",
      input_schema: structuredClone(emptyObjectSchema),
      output_schema: structuredClone(emptyObjectSchema),
      approved_source_hash: "",
    },
    "ai.analyze": {
      instructions: "",
      input_schema: {
        type: "object",
        properties: { text: { type: "string", minLength: 1 } },
        required: ["text"],
        additionalProperties: false,
      },
      output_schema: { type: "string" },
    },
    "connector.operation": {
      operation_id: "",
      connection_alias: `connection_${id.slice(0, 80)}`,
      input_schema: {
        type: "object",
        properties: { path: { type: "string", minLength: 1, maxLength: 2048 } },
        required: ["path"],
        additionalProperties: false,
      },
      output_schema: {
        type: "object",
        properties: {
          status_code: { type: "integer", minimum: 100, maximum: 599 },
        },
        required: ["status_code"],
        additionalProperties: false,
      },
      result_pointer: "",
    },
  };
  return {
    id,
    type,
    type_version: manifest.type_version,
    label:
      type === "python.function"
        ? "Action Node"
        : type === "connector.operation"
          ? "Connection Node"
          : manifest.label,
    inputs: jsonNode(type) ? { value: { source: "input", pointer: "" } } : {},
    config: configs[type],
  };
}

export function nodePorts(value: WorkflowNode): {
  inputs: GraphPort[];
  outputs: GraphPort[];
} {
  if (branchNode(value.type))
    return {
      inputs: [{ id: "control", name: "Previous step", kind: "control" }],
      outputs: branchRoutes(value).map((route) => ({
        ...route,
        kind: "control",
      })),
    };
  if (value.type === mergeNodeType || value.type === joinNodeType) {
    const schema = valueSchema(value);
    return {
      inputs: [
        {
          id: "control",
          name: value.type === joinNodeType ? "Upstream steps" : "Branch ends",
          kind: "control",
        },
      ],
      outputs: [
        {
          id: "value",
          name: "value",
          kind: "json",
          schema: schemaValid(schema) ? schema : undefined,
        },
      ],
    };
  }
  if (jsonNode(value.type)) {
    const output = valueSchema(value);
    return {
      inputs: [
        {
          id: "value",
          name: "value",
          kind: "json",
          schema: schemaValid(value.config.input_schema)
            ? value.config.input_schema
            : undefined,
        },
      ],
      outputs: [
        {
          id: "value",
          name: "value",
          kind: "json",
          schema: schemaValid(output) ? output : undefined,
        },
      ],
    };
  }

  return { inputs: [], outputs: [] };
}

/** Each visual connection changes both canonical control flow and data binding. */
export function connectionOperations(
  definition: WorkflowDefinition,
  source: string,
  target: string,
  sourceHandle?: string | null,
  targetHandle?: string | null,
  mappingId?: string,
): GraphOperation[] {
  const from = node(definition, source);
  const to = node(definition, target);
  if (controlNode(from.type) || controlNode(to.type)) {
    const port = branchNode(from.type) ? (sourceHandle ?? "") : "success";
    checkConnection(definition, source, target, port);
    if (!jsonWorkflowNode(from.type) || !jsonWorkflowNode(to.type))
      fail(
        "INCOMPATIBLE_PORTS",
        "Branch and merge nodes connect to JSON workflow steps.",
      );
    const operations: GraphOperation[] = [
      {
        op: "connect_control",
        from_node_id: source,
        port,
        to_node_id: target,
      },
    ];
    const previous = previousJsonStep(definition, source);
    const binding = previous
      ? { source: "node", node_id: previous.id, pointer: "/value" }
      : { source: "input", pointer: "" };
    if (to.type === mergeNodeType) {
      const route = mergeRoute(definition, to, source, port);
      if (!route)
        fail(
          "INVALID_MERGE",
          "Choose a branch for the Merge Node and connect one of its route ends.",
        );
      if (
        definition.edges.some(
          (edge) =>
            edge.to === target &&
            mergeRoute(definition, to, edge.from, edge.port) === route,
        )
      )
        fail(
          "INVALID_MERGE",
          "Disconnect the existing end of this route first.",
        );
      if (!Object.hasOwn(to.config, "value_schema")) {
        const schema = previous
          ? valueSchema(previous)
          : definition.input_schema;
        if (schemaValid(schema))
          operations.push({
            op: "update_node_config",
            node_id: target,
            changes: { value_schema: schema },
          });
      }
      operations.push({
        op: "set_binding",
        node_id: target,
        input_name: route + "_value",
        binding,
      });
    } else if (
      jsonNode(to.type) &&
      (previous || to.type === fieldMappingNodeType)
    ) {
      operations.push({
        op: "set_binding",
        node_id: target,
        input_name: "value",
        binding,
      });
    }
    return operations;
  }
  checkConnection(definition, source, target);
  if (
    mappingId &&
    jsonNode(from.type) &&
    jsonNode(to.type) &&
    to.type !== fieldMappingNodeType &&
    (sourceHandle == null || sourceHandle === "value") &&
    (targetHandle == null || targetHandle === "value")
  ) {
    const input = valueSchema(from);
    if (!schemasCompatible(input, to.config.input_schema)) {
      const fields = matchingFields(input, to.config.input_schema);
      if (fields.length) {
        const mapping = createNode(fieldMappingNodeType, mappingId);
        mapping.config = { input_schema: input, fields };
        mapping.inputs.value = {
          source: "node",
          node_id: source,
          pointer: "/value",
        };
        return [
          { op: "add_node", node: mapping },
          {
            op: "connect_control",
            from_node_id: source,
            to_node_id: mappingId,
            port: "success",
          },
          {
            op: "set_binding",
            node_id: target,
            input_name: "value",
            binding: { source: "node", node_id: mappingId, pointer: "/value" },
          },
          {
            op: "connect_control",
            from_node_id: mappingId,
            to_node_id: target,
            port: "success",
          },
        ];
      }
    }
  }
  const pair = connectionPorts(definition, source, target);
  if (
    (sourceHandle != null && sourceHandle !== pair.output) ||
    (targetHandle != null && targetHandle !== pair.input)
  )
    fail(
      "INCOMPATIBLE_PORTS",
      "Connect the matching output and input data ports.",
    );
  return [
    {
      op: "set_binding",
      node_id: target,
      input_name: pair.input,
      binding: { source: "node", node_id: source, pointer: `/${pair.output}` },
    },
    {
      op: "connect_control",
      from_node_id: source,
      port: "success",
      to_node_id: target,
    },
  ];
}

export function mergeRoute(
  definition: WorkflowDefinition,
  merge: WorkflowNode,
  source: string,
  sourcePort: string,
): string | undefined {
  const branch = definition.nodes.find(
    (step) => step.id === merge.config.branch_node_id,
  );
  if (
    !branch ||
    !branchNode(branch.type) ||
    branch.config.merge_node_id !== merge.id
  )
    return;
  if (source === branch.id) return sourcePort;
  const routes = definition.edges.filter(
    (edge) =>
      edge.from === branch.id && reaches(definition, edge.to, source, merge.id),
  );
  return routes.length === 1 ? routes[0].port : undefined;
}

export function previousJsonStep(
  definition: WorkflowDefinition,
  id: string,
): WorkflowNode | undefined {
  const visited = new Set<string>();
  let current: string | undefined = id;
  while (current && !visited.has(current)) {
    visited.add(current);
    const step = definition.nodes.find((item) => item.id === current);
    if (step && valueNode(step.type)) return step;
    current = definition.edges.find((edge) => edge.to === current)?.from;
  }
  return undefined;
}

/** Mirrors server patch semantics; incomplete references remain visible blockers. */
export function applyGraphOperation(
  definition: WorkflowDefinition,
  operation: GraphOperation,
): WorkflowDefinition {
  const result = clone(definition);
  const op = clone(operation);
  switch (op.op) {
    case "add_node": {
      const added = readNode(op.node);
      if (result.nodes.some((item) => item.id === added.id))
        fail("DUPLICATE_NODE", "Step IDs must be unique.");
      if (result.nodes.length >= 100)
        fail("NODE_LIMIT_EXCEEDED", "Use at most 100 steps.");
      result.nodes.push(added);
      break;
    }
    case "remove_node":
      node(result, op.node_id);
      result.nodes = result.nodes.filter((item) => item.id !== op.node_id);
      result.edges = result.edges.filter(
        (edge) => edge.from !== op.node_id && edge.to !== op.node_id,
      );
      break;
    case "update_node_config": {
      const target = node(result, op.node_id);
      target.config = { ...target.config, ...op.changes };
      if (op.label != null) target.label = op.label;
      break;
    }
    case "set_node_version": {
      const target = node(result, op.node_id);
      if (!installedVersion(target.type, op.type_version))
        fail("UNSUPPORTED_NODE", "Choose an installed version of this step.");
      target.type_version = op.type_version;
      break;
    }
    case "set_binding": {
      const target = node(result, op.node_id);
      const branch = result.nodes.find(
        (item) => item.id === target.config.branch_node_id,
      );
      const allowed =
        target.type === mergeNodeType
          ? !!branch &&
            branchRoutes(branch).some(
              (route) => route.id + "_value" === op.input_name,
            )
          : nodePorts(target).inputs.some(
              (input) => input.name === op.input_name,
            );
      if (!allowed || !validBinding(op.binding))
        fail(
          "INVALID_BINDING",
          "Choose a declared input and a canonical data binding.",
        );
      target.inputs[op.input_name] = op.binding;
      break;
    }
    case "remove_binding":
      delete node(result, op.node_id).inputs[op.input_name];
      break;
    case "connect_control":
      checkConnection(result, op.from_node_id, op.to_node_id, op.port);
      if (
        !jsonWorkflowNode(node(result, op.from_node_id).type) ||
        !jsonWorkflowNode(node(result, op.to_node_id).type)
      )
        connectionPorts(result, op.from_node_id, op.to_node_id);
      result.edges.push({
        from: op.from_node_id,
        port: op.port,
        to: op.to_node_id,
      });
      break;
    case "disconnect_control": {
      node(result, op.from_node_id);
      node(result, op.to_node_id);
      const index = result.edges.findIndex(
        (edge) =>
          edge.from === op.from_node_id &&
          edge.to === op.to_node_id &&
          edge.port === op.port,
      );
      if (index < 0) fail("UNKNOWN_EDGE", "This connection no longer exists.");
      result.edges.splice(index, 1);
      break;
    }
    case "set_entry_node":
      node(result, op.node_id);
      result.entry_node_id = op.node_id;
      break;
    case "set_outputs":
      if (
        Object.entries(op.outputs).some(
          ([name, value]) => !identifier.test(name) || !validBinding(value),
        )
      )
        fail("INVALID_BINDING", "Choose canonical workflow output bindings.");
      result.outputs = op.outputs as WorkflowDefinition["outputs"];
      break;
    case "set_layout":
      result.ui = op.ui;
      break;
    case "set_input_schema":
      result.input_schema = op.schema;
      break;
    case "set_connection_binding":
      if (
        !identifier.test(op.alias) ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(
          op.connection_id,
        )
      )
        fail(
          "INVALID_CONNECTION_BINDING",
          "Choose a valid account alias and connector account.",
        );
      result.connection_bindings[op.alias] = op.connection_id;
      break;
    case "remove_connection_binding":
      delete result.connection_bindings[op.alias];
      break;
    case "set_metadata":
      validateMetadata(op.name, op.description);
      if (op.name != null) result.name = op.name;
      if (op.description != null) result.description = op.description;
      break;
    case "set_policy": {
      const value = op.policy;
      if (
        typeof value.max_parallel_steps !== "number" ||
        !Number.isInteger(value.max_parallel_steps) ||
        value.max_parallel_steps < 1 ||
        value.max_parallel_steps > 8 ||
        (value.execution_profile !== "dag.v1" &&
          value.max_parallel_steps !== 1) ||
        (Object.hasOwn(value, "execution_profile") &&
          value.execution_profile !== "dag.v1") ||
        typeof value.max_ai_tokens !== "number" ||
        !Number.isInteger(value.max_ai_tokens) ||
        value.max_ai_tokens < 0 ||
        value.max_ai_tokens > 100 * aiNodeOutputTokens ||
        typeof value.max_external_actions !== "number" ||
        !Number.isInteger(value.max_external_actions) ||
        value.max_external_actions < 0 ||
        value.max_external_actions > 100 ||
        typeof value.run_timeout_seconds !== "number" ||
        !Number.isInteger(value.run_timeout_seconds) ||
        value.run_timeout_seconds < 1 ||
        value.run_timeout_seconds > 1800 ||
        typeof value.max_attempts !== "number" ||
        !Number.isInteger(value.max_attempts) ||
        value.max_attempts < 1 ||
        value.max_attempts > 3 ||
        Object.keys(value).length !==
          (value.execution_profile === "dag.v1" ? 6 : 5)
      )
        fail("INVALID_POLICY", "Use the supported execution limits.");
      result.policy = value as unknown as WorkflowDefinition["policy"];
      break;
    }
  }
  return clone(result);
}

/** Build a bounded canonical patch, preserving node order and server-owned identity. */
export function diffGraph(
  original: WorkflowDefinition,
  current: WorkflowDefinition,
): Patch {
  clone(original);
  clone(current);
  for (const field of [
    "workflow_id",
    "revision",
    "graph_schema_version",
  ] as const)
    if (!equal(original[field], current[field]))
      fail(
        "IMMUTABLE_CHANGE",
        "This change cannot be made through graph editing.",
      );
  if (
    new Set(current.nodes.map((item) => item.id)).size !== current.nodes.length
  )
    fail("DUPLICATE_NODE", "Step IDs must be unique.");
  const retained = new Set<string>();
  let index = 0;
  for (const desired of current.nodes) {
    const found = original.nodes.findIndex(
      (item, ordinal) => ordinal >= index && item.id === desired.id,
    );
    if (found < 0) break;
    const before = original.nodes[found];
    if (
      before.type !== desired.type ||
      Object.keys(before.config).some((key) => !(key in desired.config))
    )
      break;
    retained.add(desired.id);
    index = found + 1;
  }
  const operations: GraphOperation[] = [];
  for (const alias of Object.keys(original.connection_bindings))
    if (!(alias in current.connection_bindings))
      operations.push({ op: "remove_connection_binding", alias });
  for (const [alias, connection_id] of Object.entries(
    current.connection_bindings,
  ))
    if (original.connection_bindings[alias] !== connection_id)
      operations.push({ op: "set_connection_binding", alias, connection_id });
  const remainingEdges = original.edges.filter(
    (edge) => retained.has(edge.from) && retained.has(edge.to),
  );
  // Control edges, like nodes, append through the API. Retain only the
  // desired ordered prefix and reconnect the remainder to preserve exact IR.
  const retainedEdges = new Set<string>();
  let edgeIndex = 0;
  for (const desired of current.edges) {
    const found = remainingEdges.findIndex(
      (edge, ordinal) =>
        ordinal >= edgeIndex && edgeKey(edge) === edgeKey(desired),
    );
    if (found < 0) break;
    retainedEdges.add(edgeKey(desired));
    edgeIndex = found + 1;
  }
  for (const edge of remainingEdges)
    if (!retainedEdges.has(edgeKey(edge)))
      operations.push({
        op: "disconnect_control",
        from_node_id: edge.from,
        to_node_id: edge.to,
        port: edge.port,
      });
  for (const before of original.nodes)
    if (!retained.has(before.id))
      operations.push({ op: "remove_node", node_id: before.id });
  for (const desired of current.nodes) {
    if (!retained.has(desired.id))
      operations.push({ op: "add_node", node: desired });
    else {
      const before = node(original, desired.id);
      if (before.type_version !== desired.type_version)
        operations.push({
          op: "set_node_version",
          node_id: desired.id,
          type_version: desired.type_version,
        });
      const changes = Object.fromEntries(
        Object.entries(desired.config).filter(
          ([key, value]) => !equal(before.config[key], value),
        ),
      );
      const label =
        before.label === desired.label ? {} : { label: desired.label };
      if (Object.keys(changes).length || before.label !== desired.label)
        operations.push({
          op: "update_node_config",
          node_id: desired.id,
          changes,
          ...label,
        });
      for (const [name, binding] of Object.entries(desired.inputs))
        if (!equal(before.inputs[name], binding))
          operations.push({
            op: "set_binding",
            node_id: desired.id,
            input_name: name,
            binding,
          });
      for (const name of Object.keys(before.inputs))
        if (!(name in desired.inputs))
          operations.push({
            op: "remove_binding",
            node_id: desired.id,
            input_name: name,
          });
    }
  }
  if (!equal(original.policy, current.policy))
    operations.push({ op: "set_policy", policy: current.policy });
  for (const edge of current.edges)
    if (!retainedEdges.has(edgeKey(edge)))
      operations.push({
        op: "connect_control",
        from_node_id: edge.from,
        to_node_id: edge.to,
        port: edge.port,
      });
  if (
    original.name !== current.name ||
    original.description !== current.description
  ) {
    validateMetadata(current.name, current.description);
    operations.push({
      op: "set_metadata",
      name: current.name,
      description: current.description,
    });
  }
  if (!equal(original.input_schema, current.input_schema))
    operations.push({ op: "set_input_schema", schema: current.input_schema });
  if (!equal(original.outputs, current.outputs))
    operations.push({ op: "set_outputs", outputs: current.outputs });
  if (original.entry_node_id !== current.entry_node_id) {
    if (!current.entry_node_id)
      fail("INVALID_ENTRY", "Select a first step before saving this change.");
    operations.push({ op: "set_entry_node", node_id: current.entry_node_id });
  }
  if (!equal(original.ui ?? {}, current.ui ?? {}))
    operations.push({ op: "set_layout", ui: current.ui ?? {} });
  if (operations.length > 100)
    fail(
      "OPERATION_LIMIT_EXCEEDED",
      "Save smaller groups of changes, with at most 100 operations.",
    );
  return { operations: clone(operations) };
}

export function graphIssues(definition: WorkflowDefinition): GraphIssue[] {
  const issues: GraphIssue[] = [];
  const functions = definition.nodes.filter((item) => jsonNode(item.type));
  if (functions.length) {
    if (definition.nodes.some((item) => !jsonWorkflowNode(item.type)))
      issues.push({
        code: "PYTHON_PROFILE_UNSUPPORTED",
        message:
          "Use Actions, AI Nodes, connectors and Conditional Nodes in a JSON workflow.",
      });
    if (
      definition.policy.execution_profile !== "dag.v1" &&
      definition.policy.max_attempts !== 1
    )
      issues.push({
        code: "PYTHON_RETRY_UNSUPPORTED",
        message:
          "JSON workflows run each step once. Set maximum attempts to one.",
      });
    const aiSteps = functions.filter((item) => item.type === "ai.analyze");
    if (definition.policy.max_ai_tokens < aiSteps.length * aiNodeOutputTokens)
      issues.push({
        code: "AI_NODE_BUDGET_REQUIRED",
        message: `Allow at least ${aiNodeOutputTokens} output tokens per AI Node.`,
      });
    for (const item of functions) {
      if (
        item.type === "ai.analyze" &&
        (typeof item.config.instructions !== "string" ||
          !item.config.instructions.trim() ||
          Array.from(item.config.instructions).length > 4000)
      )
        issues.push({
          code: "AI_NODE_INSTRUCTIONS_REQUIRED",
          nodeId: item.id,
          message:
            "Enter 1 to 4,000 characters of instructions for this AI Node.",
        });
      if (item.type === "connector.operation") {
        if (
          typeof item.config.operation_id !== "string" ||
          !item.config.operation_id
        )
          issues.push({
            code: "CONNECTOR_OPERATION_UNKNOWN",
            nodeId: item.id,
            message: "Choose a versioned operation from the connector catalog.",
          });
        const alias = item.config.connection_alias;
        if (typeof alias !== "string" || !definition.connection_bindings[alias])
          issues.push({
            code: "CONNECTOR_CONNECTION_REQUIRED",
            nodeId: item.id,
            message:
              "Choose an active account grant for this connector operation.",
          });
      }
      if (
        !schemaValid(item.config.input_schema) ||
        !schemaValid(valueSchema(item))
      )
        issues.push({
          code:
            item.type === "python.function"
              ? "PYTHON_SCHEMA_INVALID"
              : item.type === "ai.analyze"
                ? "AI_NODE_SCHEMA_INVALID"
                : item.type === fieldMappingNodeType
                  ? "INVALID_FIELD_MAPPING"
                  : "CONNECTOR_SCHEMA_INVALID",
          nodeId: item.id,
          message:
            item.type === fieldMappingNodeType
              ? "Choose input fields and distinct output names, or use automatic mapping."
              : "Declare supported input and output schemas for this JSON step.",
        });
      if (item.type === "python.function" && !item.config.approved_source_hash)
        issues.push({
          code: "PYTHON_SOURCE_UNAPPROVED",
          nodeId: item.id,
          message:
            "Review and approve this exact function source before publishing.",
        });
      const binding = item.inputs.value;
      const source =
        binding?.source === "input"
          ? schemaAtPointer(definition.input_schema, binding.pointer)
          : binding?.source === "node"
            ? (() => {
                const producer = definition.nodes.find(
                  (node) => node.id === binding.node_id,
                );
                return producer &&
                  valueNode(producer.type) &&
                  binding.pointer === "/value"
                  ? valueSchema(producer)
                  : null;
              })()
            : null;
      if (binding && !schemasCompatible(source, item.config.input_schema))
        issues.push({
          code:
            item.type === "python.function"
              ? "PYTHON_BINDING_SCHEMA_MISMATCH"
              : item.type === fieldMappingNodeType
                ? "FIELD_MAPPING_INPUT_MISMATCH"
                : "CONNECTOR_BINDING_SCHEMA_MISMATCH",
          nodeId: item.id,
          message:
            "Connect a guaranteed value matching this step's declared input schema.",
        });
    }
  }
  const ids = new Set(definition.nodes.map((item) => item.id));
  if (!definition.nodes.length)
    issues.push({
      code: "EMPTY_GRAPH",
      message: "Add steps to build this workflow.",
    });
  if (!ids.has(definition.entry_node_id))
    issues.push({
      code: "INVALID_ENTRY",
      message: "Select an existing first step.",
    });
  if (!Object.keys(definition.outputs).length)
    issues.push({
      code: "MISSING_OUTPUT",
      message: "Select the workflow result output.",
    });
  const check = (binding: Binding, nodeId?: string) => {
    if (binding.source === "node" && !ids.has(binding.node_id))
      issues.push({
        code: "DANGLING_BINDING",
        message: `A referenced step (${binding.node_id}) was removed. Reconnect this input.`,
        nodeId,
      });
    else if (
      binding.source === "node" &&
      nodeId &&
      !reaches(definition, binding.node_id, nodeId)
    )
      issues.push({
        code: "DISCONNECTED_BINDING",
        message: "Reconnect the control path for this input's data source.",
        nodeId,
      });
  };
  for (const item of definition.nodes) {
    if (!installedVersion(item.type, item.type_version))
      issues.push({
        code: "UNSUPPORTED_NODE",
        message: "This step is unavailable in the installed palette.",
        nodeId: item.id,
      });
    for (const port of nodePorts(item).inputs)
      if (port.kind !== "control" && !item.inputs[port.id])
        issues.push({
          code: "MISSING_BINDING",
          message: `Connect the ${port.name} input.`,
          nodeId: item.id,
        });
    for (const binding of Object.values(item.inputs)) check(binding, item.id);
    const outgoing = definition.edges.filter((edge) => edge.from === item.id);
    const incoming = definition.edges.filter((edge) => edge.to === item.id);
    if (branchNode(item.type)) {
      if (
        item.type === conditionalNodeType
          ? !item.config.condition
          : !item.config.selector || !matchCases(item).length
      )
        issues.push({
          code: "CONDITION_REQUIRED",
          message: "Save the condition or cases for this step.",
          nodeId: item.id,
        });
      const routes = branchRoutes(item);
      if (
        outgoing.length !== routes.length ||
        routes.some((route) => !outgoing.some((edge) => edge.port === route.id))
      )
        issues.push({
          code: "INVALID_BRANCH",
          message: "Connect every route from this step.",
          nodeId: item.id,
        });
    }
    if (item.type === mergeNodeType) {
      const branch = definition.nodes.find(
        (step) => step.id === item.config.branch_node_id,
      );
      if (
        !branch ||
        branch.config.merge_node_id !== item.id ||
        branchRoutes(branch).some((route) => !item.inputs[route.id + "_value"])
      )
        issues.push({
          code: "INVALID_MERGE",
          nodeId: item.id,
          message:
            "Pair this merge with its branch and connect the end of every route.",
        });
    }
    if (
      (definition.policy.execution_profile !== "dag.v1" &&
        !branchNode(item.type) &&
        outgoing.length > 1) ||
      (item.type !== mergeNodeType &&
        item.type !== joinNodeType &&
        incoming.length > 1)
    )
      issues.push({
        code: "NONLINEAR_GRAPH",
        message: "Enable parallel paths and connect their ends to a Join.",
        nodeId: item.id,
      });
    if (
      item.type === joinNodeType &&
      (definition.policy.execution_profile !== "dag.v1" ||
        incoming.length < 2 ||
        new Set(incoming.map((edge) => edge.from)).size !== incoming.length)
    )
      issues.push({
        code: "INVALID_JOIN",
        message:
          "Enable parallel paths and connect at least two distinct upstream steps.",
        nodeId: item.id,
      });
  }
  for (const binding of Object.values(definition.outputs)) check(binding);
  for (const edge of definition.edges)
    if (!ids.has(edge.from) || !ids.has(edge.to))
      issues.push({
        code: "DANGLING_EDGE",
        message: "Remove a connection to a missing step.",
      });
    else if (reaches(definition, edge.to, edge.from))
      issues.push({
        code: "CYCLE",
        message: "Disconnect the cycle before publishing.",
        nodeId: edge.to,
      });
  return issues;
}

export function orderedNodes(definition: WorkflowDefinition): WorkflowNode[] {
  const result: WorkflowNode[] = [];
  const visited = new Set<string>();
  const visit = (id: string) => {
    const current = definition.nodes.find((item) => item.id === id);
    if (!current || visited.has(current.id)) return;
    if (
      (current.type === mergeNodeType || current.type === joinNodeType) &&
      definition.edges.some((edge) => edge.to === id && !visited.has(edge.from))
    )
      return;
    result.push(current);
    visited.add(current.id);
    for (const edge of definition.edges) if (edge.from === id) visit(edge.to);
  };
  visit(definition.entry_node_id);
  for (const item of definition.nodes)
    if (!visited.has(item.id)) {
      visited.add(item.id);
      result.push(item);
    }
  return result;
}

export function commonResultStep(
  definition: WorkflowDefinition,
  id: string,
): boolean {
  if (!reaches(definition, definition.entry_node_id, id)) return false;
  const pending = [definition.entry_node_id];
  const visited = new Set<string>();
  while (pending.length) {
    const current = pending.pop()!;
    if (current === id || visited.has(current)) continue;
    visited.add(current);
    const successors = definition.edges.filter((edge) => edge.from === current);
    const step = definition.nodes.find((node) => node.id === current);
    if (
      !successors.length ||
      (step &&
        branchNode(step.type) &&
        branchRoutes(step).some(
          (route) => !successors.some((edge) => edge.port === route.id),
        ))
    )
      return false;
    pending.push(...successors.map((edge) => edge.to));
  }
  return true;
}

export function editorProjection(
  definition: WorkflowDefinition,
): GraphProjection {
  const issues = graphIssues(definition);
  const positions = object(definition.ui?.positions)
    ? definition.ui.positions
    : {};
  return {
    nodes: definition.nodes.map((item, index) => {
      const saved = positions[item.id];
      const position =
        object(saved) &&
        typeof saved.x === "number" &&
        Number.isFinite(saved.x) &&
        typeof saved.y === "number" &&
        Number.isFinite(saved.y)
          ? { x: saved.x, y: saved.y }
          : { x: index * 280, y: 60 };
      return {
        id: item.id,
        position,
        data: {
          label: item.label,
          type: item.type,
          ...nodePorts(item),
          issues: issues.filter((issue) => issue.nodeId === item.id),
        },
      };
    }),
    edges: definition.edges.map((edge) => {
      const from = definition.nodes.find((item) => item.id === edge.from);
      const to = definition.nodes.find((item) => item.id === edge.to);
      const control =
        (!!from && controlNode(from.type)) || (!!to && controlNode(to.type));
      return {
        id: edgeKey(edge),
        source: edge.from,
        target: edge.to,
        port: edge.port,
        label:
          from && branchNode(from.type)
            ? branchRoutes(from).find((route) => route.id === edge.port)?.name
            : undefined,
        ...(control
          ? {
              sourceHandle: from && branchNode(from.type) ? edge.port : "value",
              targetHandle: to && controlNode(to.type) ? "control" : "value",
            }
          : from && to && jsonNode(from.type) && jsonNode(to.type)
            ? { sourceHandle: "value", targetHandle: "value" }
            : {}),
      };
    }),
    issues,
  };
}
