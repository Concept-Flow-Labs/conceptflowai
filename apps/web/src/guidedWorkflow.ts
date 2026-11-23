import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  connectionOperations,
  GraphError,
  type GraphOperation,
  type WorkflowNode,
} from "./graph";
import {
  emptyObjectSchema,
  isObject,
  schemaValid,
  valueIssues,
  type JsonSchema,
} from "./functionSchemas";

export type ActionConversation = {
  requirements: string;
  job?: string;
  phase?: "clarify" | "generate" | "test";
  answers?: Record<string, string>;
  confirmed?: string;
};

export function conversation(
  definition: WorkflowDefinition,
  nodeId: string,
): ActionConversation {
  const sessions = definition.ui?.guided_actions;
  const saved = isObject(sessions) ? sessions[nodeId] : undefined;
  return isObject(saved) && typeof saved.requirements === "string"
    ? (saved as ActionConversation)
    : { requirements: "" };
}

export function withConversation(
  definition: WorkflowDefinition,
  nodeId: string,
  value: ActionConversation,
): WorkflowDefinition {
  return {
    ...definition,
    ui: {
      ...definition.ui,
      guided_builder: true,
      guided_actions: {
        ...(isObject(definition.ui?.guided_actions) &&
          definition.ui.guided_actions),
        [nodeId]: value,
      },
    },
  };
}

export function nodeReady(definition: WorkflowDefinition, node: WorkflowNode) {
  if (node.type === "python.function") {
    const phase = conversation(definition, node.id).phase;
    return (
      !!node.config.source &&
      !!node.config.approved_source_hash &&
      phase !== "clarify" &&
      phase !== "generate"
    );
  }
  if (node.type === "ai.analyze")
    return (
      typeof node.config.instructions === "string" &&
      !!node.config.instructions.trim()
    );
  const alias = node.config.connection_alias;
  return typeof alias === "string" && !!definition.connection_bindings[alias];
}

export const connectorBodySchema: JsonSchema = {
  type: "string",
  description:
    "JSON text containing the response from the approved HTTPS endpoint",
};

export function guidedConnectionOperations(
  definition: WorkflowDefinition,
  link: {
    source: string;
    target: string;
    sourceHandle?: string | null;
    targetHandle?: string | null;
  },
): GraphOperation[] {
  const target = definition.nodes.find((node) => node.id === link.target);
  if (
    target?.type === "connector.operation" &&
    target.inputs.value?.source === "literal"
  ) {
    if (
      [link.sourceHandle, link.targetHandle].some(
        (handle) => handle != null && handle !== "value",
      )
    )
      throw new GraphError("INCOMPATIBLE_PORTS", "Connect the matching ports.");
    // The connector still fetches its configured URL. The edge sets execution order.
    return [
      {
        op: "connect_control",
        from_node_id: link.source,
        to_node_id: link.target,
        port: "success",
      },
    ];
  }
  return connectionOperations(
    definition,
    link.source,
    link.target,
    link.sourceHandle,
    link.targetHandle,
  );
}

export function approvedEndpoint(
  value: string,
  permissions: Record<string, unknown>,
): string | undefined {
  try {
    const url = new URL(value);
    const resources = permissions.allowed_resource_ids;
    if (
      url.protocol === "https:" &&
      !url.username &&
      !url.password &&
      !url.search &&
      !url.hash &&
      url.origin === permissions.base_url &&
      isObject(resources) &&
      Array.isArray(resources.path) &&
      resources.path.includes(url.pathname)
    )
      return url.pathname;
  } catch {
    return undefined;
  }
}

function sample(schema: JsonSchema, index = 0): unknown {
  if (Array.isArray(schema.enum)) return schema.enum[index];
  if (Object.hasOwn(schema, "const")) return schema.const;
  switch (schema.type) {
    case "object":
      return Object.fromEntries(
        Object.entries(isObject(schema.properties) ? schema.properties : {})
          .filter(
            ([key]) =>
              Array.isArray(schema.required) && schema.required.includes(key),
          )
          .map(([key, nested]) => [key, sample(nested as JsonSchema, index)]),
      );
    case "array":
      return Array.from(
        { length: Math.min(20, Number(schema.minItems ?? 0)) },
        (_, item) =>
          sample(schema.items as JsonSchema, schema.uniqueItems ? item : 0),
      );
    case "number":
    case "integer": {
      const lower = Number(schema.minimum ?? Number.NEGATIVE_INFINITY);
      const upper = Number(schema.maximum ?? Number.POSITIVE_INFINITY);
      return Math.max(lower, Math.min(index, upper));
    }
    case "boolean":
      return index % 2 !== 0;
    case "string": {
      const length = Math.max(Number(schema.minLength ?? 0), 1);
      if (length > 1000) return undefined;
      return Number(schema.maxLength) === 0
        ? ""
        : String.fromCodePoint(97 + index).repeat(length);
    }
    default:
      return null;
  }
}

export function inputExample(schema: unknown): string | null {
  if (!schemaValid(schema)) return null;
  const value = sample(schema ?? emptyObjectSchema);
  return valueIssues(schema, value).length
    ? null
    : JSON.stringify(value, null, 2);
}
