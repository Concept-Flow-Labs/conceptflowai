import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  emptyObjectSchema,
  schemaValid,
  schemasCompatible,
} from "./functionSchemas";
import {
  applyGraphOperation,
  blankWorkflow,
  createNode,
  editorProjection,
  filterConfigValid,
  GraphError,
  orderedNodes,
  rawSourceColumns,
  type GraphOperation,
  type InstalledNodeType,
  connectionOperations,
  jsonNode,
} from "./graph";

function exactTableBinding(
  node: WorkflowDefinition["nodes"][number],
  source: string,
): boolean {
  const binding = node.inputs.table_artifact;
  return (
    binding?.source === "node" &&
    binding.node_id === source &&
    binding.pointer === "/table_artifact" &&
    Object.keys(binding).length === 3
  );
}
function filterInsertion(definition: WorkflowDefinition) {
  if (definition.nodes.some((node) => node.type === "table.filter"))
    return null;
  const reader = definition.nodes.find(
    (node) => node.id === definition.entry_node_id,
  );
  if (
    !reader ||
    !["file.read_csv", "file.read_xlsx"].includes(reader.type) ||
    definition.edges.some((edge) => edge.to === reader.id)
  )
    return null;
  const edges = definition.edges.filter((edge) => edge.from === reader.id);
  const target =
    edges.length === 1 && edges[0].port === "success"
      ? definition.nodes.find((node) => node.id === edges[0].to)
      : null;
  if (
    !target ||
    target.type !== "table.aggregate" ||
    definition.edges.filter((edge) => edge.to === target.id).length !== 1 ||
    !exactTableBinding(target, reader.id)
  )
    return null;
  return { reader, target };
}
export function filterInsertionAvailable(
  definition: WorkflowDefinition,
): boolean {
  return filterInsertion(definition) !== null;
}
/** Add one filter in the known reader/calculation gap, preserving authored IDs. */
export function insertFilterOperations(
  definition: WorkflowDefinition,
  id: string,
  position?: { x: number; y: number },
): GraphOperation[] {
  const placement = filterInsertion(definition);
  if (!placement)
    throw new GraphError(
      "FILTER_INSERTION_UNAVAILABLE",
      "Connect the first CSV or XLSX reader directly to a calculation before adding one filter.",
    );
  const { reader, target } = placement;
  const positions = Object.fromEntries(
    editorProjection(definition).nodes.map((node) => [node.id, node.position]),
  );
  positions[id] = position ?? {
    x: positions[reader.id].x + 140,
    y: positions[reader.id].y + 180,
  };
  return [
    {
      op: "disconnect_control",
      from_node_id: reader.id,
      port: "success",
      to_node_id: target.id,
    },
    { op: "add_node", node: createNode("table.filter", id) },
    {
      op: "set_binding",
      node_id: id,
      input_name: "table_artifact",
      binding: {
        source: "node",
        node_id: reader.id,
        pointer: "/table_artifact",
      },
    },
    {
      op: "set_binding",
      node_id: target.id,
      input_name: "table_artifact",
      binding: { source: "node", node_id: id, pointer: "/table_artifact" },
    },
    {
      op: "connect_control",
      from_node_id: reader.id,
      port: "success",
      to_node_id: id,
    },
    {
      op: "connect_control",
      from_node_id: id,
      port: "success",
      to_node_id: target.id,
    },
    { op: "set_layout", ui: { ...definition.ui, positions } },
  ];
}
/** Repair a recognized filter gap on deletion; malformed drafts retain blockers. */
export function removeNodeOperations(
  definition: WorkflowDefinition,
  id: string,
): GraphOperation[] {
  const selected = definition.nodes.find((node) => node.id === id);
  const removal: GraphOperation[] = [{ op: "remove_node", node_id: id }];
  if (selected && jsonNode(selected.type)) {
    const previous = definition.nodes.find((node) =>
      definition.edges.some((edge) => edge.from === node.id && edge.to === id),
    );
    const next = definition.nodes.find((node) =>
      definition.edges.some((edge) => edge.from === id && edge.to === node.id),
    );
    if (next && definition.entry_node_id === id) {
      removal.push({ op: "set_entry_node", node_id: next.id });
      if (selected.inputs.value?.source === "input")
        removal.push({
          op: "set_binding",
          node_id: next.id,
          input_name: "value",
          binding: selected.inputs.value,
        });
    }
    if (
      previous &&
      next &&
      schemasCompatible(previous.config.output_schema, next.config.input_schema)
    ) {
      removal.push(
        {
          op: "set_binding",
          node_id: next.id,
          input_name: "value",
          binding: { source: "node", node_id: previous.id, pointer: "/value" },
        },
        {
          op: "connect_control",
          from_node_id: previous.id,
          to_node_id: next.id,
          port: "success",
        },
      );
    }
    if (
      definition.outputs.result?.source === "node" &&
      definition.outputs.result.node_id === id
    )
      removal.push({
        op: "set_outputs",
        outputs: previous
          ? {
              result: {
                source: "node",
                node_id: previous.id,
                pointer: "/value",
              },
            }
          : {},
      });
    if (
      selected.type === "connector.operation" &&
      typeof selected.config.connection_alias === "string" &&
      !definition.nodes.some(
        (node) =>
          node.id !== id &&
          node.config.connection_alias === selected.config.connection_alias,
      )
    )
      removal.push({
        op: "remove_connection_binding",
        alias: selected.config.connection_alias,
      });
    return removal;
  }
  if (selected?.type !== "table.filter") return removal;
  const incoming = definition.edges.filter((edge) => edge.to === id);
  const outgoing = definition.edges.filter((edge) => edge.from === id);
  const reader =
    incoming.length === 1 && incoming[0].port === "success"
      ? definition.nodes.find((node) => node.id === incoming[0].from)
      : null;
  const target =
    outgoing.length === 1 && outgoing[0].port === "success"
      ? definition.nodes.find((node) => node.id === outgoing[0].to)
      : null;
  if (
    !reader ||
    !target ||
    reader.id !== definition.entry_node_id ||
    !["file.read_csv", "file.read_xlsx"].includes(reader.type) ||
    target.type !== "table.aggregate" ||
    definition.edges.some((edge) => edge.to === reader.id) ||
    definition.edges.filter((edge) => edge.from === reader.id).length !== 1 ||
    definition.edges.filter((edge) => edge.to === target.id).length !== 1 ||
    !exactTableBinding(selected, reader.id) ||
    !exactTableBinding(target, id)
  )
    return removal;
  const positions = Object.fromEntries(
    editorProjection(definition)
      .nodes.filter((node) => node.id !== id)
      .map((node) => [node.id, node.position]),
  );
  return [
    ...removal,
    {
      op: "set_binding",
      node_id: target.id,
      input_name: "table_artifact",
      binding: {
        source: "node",
        node_id: reader.id,
        pointer: "/table_artifact",
      },
    },
    {
      op: "connect_control",
      from_node_id: reader.id,
      port: "success",
      to_node_id: target.id,
    },
    { op: "set_layout", ui: { ...definition.ui, positions } },
  ];
}
export function filterConfigOperations(
  definition: WorkflowDefinition,
  id: string,
  config: Record<string, unknown>,
): GraphOperation[] {
  if (!filterConfigValid(config))
    throw new GraphError(
      "FILTER_CONFIG_INVALID",
      "Review the filter columns, comparison types and values.",
    );
  if (definition.nodes.find((node) => node.id === id)?.type !== "table.filter")
    throw new GraphError(
      "UNKNOWN_NODE",
      "Choose the filter step to apply these settings.",
    );
  const nodes = orderedNodes(definition);
  const reader = nodes[0];
  if (
    !reader ||
    !["file.read_csv", "file.read_xlsx"].includes(reader.type) ||
    !Array.isArray(reader.config.required_columns) ||
    reader.config.required_columns.some((value) => typeof value !== "string")
  )
    throw new GraphError(
      "FILTER_COLUMN_REQUIRED",
      "Review the first reader's required source columns.",
    );
  const required = rawSourceColumns({
    ...definition,
    nodes: definition.nodes.map((node) =>
      node.id === id ? { ...node, config: { ...config } } : node,
    ),
  });
  if (required.length > 100)
    throw new GraphError(
      "FILTER_COLUMN_LIMIT_EXCEEDED",
      "Use at most 100 required source columns across the reader, filter and first calculation.",
    );
  return [
    { op: "update_node_config", node_id: id, changes: config },
    {
      op: "update_node_config",
      node_id: reader.id,
      changes: { required_columns: required },
    },
  ];
}

export function applyCanvasOperations(
  definition: WorkflowDefinition,
  operations: GraphOperation[],
): WorkflowDefinition {
  return operations.reduce((current, operation) => {
    // React Flow emits companion edge removals after removing their node.
    // Canonical node removal already clears those edges.
    if (
      operation.op === "disconnect_control" &&
      !current.edges.some(
        (edge) =>
          edge.from === operation.from_node_id &&
          edge.to === operation.to_node_id &&
          edge.port === operation.port,
      )
    )
      return current;
    if (
      operation.op === "remove_node" &&
      !current.nodes.some((node) => node.id === operation.node_id)
    )
      return current;
    return applyGraphOperation(current, operation);
  }, definition);
}

export function addNodeOperations(
  definition: WorkflowDefinition,
  type: InstalledNodeType,
  id: string,
  position?: { x: number; y: number },
): GraphOperation[] {
  if (type === "table.filter")
    return insertFilterOperations(definition, id, position);
  if (
    (jsonNode(type) && definition.nodes.some((node) => !jsonNode(node.type))) ||
    (!jsonNode(type) && definition.nodes.some((node) => jsonNode(node.type)))
  )
    throw new GraphError(
      "PYTHON_PROFILE_UNSUPPORTED",
      "Use separate workflows for JSON functions/connectors and reporting steps.",
    );
  const operations: GraphOperation[] = [
    { op: "add_node", node: createNode(type, id) },
  ];
  if (jsonNode(type)) {
    const added = operations[0];
    if (added.op === "add_node") {
      const addedNode = added.node as WorkflowDefinition["nodes"][number];
      const previous = orderedNodes(definition).at(-1);
      addedNode.inputs = {
        value: previous
          ? { source: "node", node_id: previous.id, pointer: "/value" }
          : { source: "input", pointer: "" },
      };
      const defaultReportInput =
        JSON.stringify(definition.input_schema) ===
        JSON.stringify(blankWorkflow("draft", "Draft").input_schema);
      const schema =
        previous?.config.output_schema ??
        (!defaultReportInput && schemaValid(definition.input_schema)
          ? definition.input_schema
          : emptyObjectSchema);
      if (type === "python.function")
        addedNode.config = {
          ...addedNode.config,
          input_schema: structuredClone(schema),
          output_schema: structuredClone(schema),
        };
      if (!definition.nodes.length)
        operations.unshift({
          op: "set_input_schema",
          schema: structuredClone(addedNode.config.input_schema) as Record<
            string,
            unknown
          >,
        });
      operations.push({
        op: "set_policy",
        policy: {
          ...definition.policy,
          max_attempts: 1,
          max_external_actions:
            type === "connector.operation"
              ? Math.max(10, definition.policy.max_external_actions)
              : definition.policy.max_external_actions,
        },
      });
      if (
        previous &&
        schemasCompatible(
          previous.config.output_schema,
          addedNode.config.input_schema,
        )
      ) {
        const intermediate = applyCanvasOperations(definition, operations);
        operations.push(...connectionOperations(intermediate, previous.id, id));
      }
      operations.push({
        op: "set_outputs",
        outputs: { result: { source: "node", node_id: id, pointer: "/value" } },
      });
    }
  }
  if (type === "file.read_csv") {
    const value = definition.input_schema.properties;
    const properties =
      typeof value === "object" && value !== null && !Array.isArray(value)
        ? (value as Record<string, unknown>)
        : {};
    const salesFile = properties.sales_file;
    const compatible =
      typeof salesFile === "object" &&
      salesFile !== null &&
      !Array.isArray(salesFile) &&
      (salesFile as Record<string, unknown>).type === "string";
    if (
      !compatible ||
      !Array.isArray(definition.input_schema.required) ||
      !definition.input_schema.required.includes("sales_file")
    ) {
      const standard = blankWorkflow("draft", definition.name).input_schema;
      operations.unshift({
        op: "set_input_schema",
        schema: {
          ...definition.input_schema,
          type: "object",
          properties: {
            ...properties,
            sales_file: compatible
              ? salesFile
              : (standard.properties as Record<string, unknown>).sales_file,
          },
          required: [
            ...new Set([
              ...(Array.isArray(definition.input_schema.required)
                ? definition.input_schema.required
                : []),
              "sales_file",
            ]),
          ],
        },
      });
    }
  }
  if (!definition.nodes.length)
    operations.push({ op: "set_entry_node", node_id: id });
  if (type === "artifact.output" && !definition.outputs.report)
    operations.push({
      op: "set_outputs",
      outputs: {
        ...definition.outputs,
        report: { source: "node", node_id: id, pointer: "/artifact_id" },
      },
    });
  const positions = Object.fromEntries(
    editorProjection(definition).nodes.map((node) => [node.id, node.position]),
  );
  positions[id] = position ?? {
    x: 60 + (definition.nodes.length % 3) * 280,
    y: 60 + Math.floor(definition.nodes.length / 3) * 200,
  };
  operations.push({ op: "set_layout", ui: { ...definition.ui, positions } });
  return operations;
}

/** Keep an account edit local when imported nodes deliberately share an alias. */
export function connectorConfigurationOperations(
  definition: WorkflowDefinition,
  nodeId: string,
  changes: Record<string, unknown>,
  connectionId: string,
): GraphOperation[] {
  const selected = definition.nodes.find((node) => node.id === nodeId);
  if (selected?.type !== "connector.operation")
    throw new GraphError(
      "UNKNOWN_NODE",
      "Choose a connector step to apply these settings.",
    );
  const previousAlias = String(selected.config.connection_alias ?? "");
  const shared = definition.nodes.some(
    (node) =>
      node.id !== nodeId &&
      node.type === "connector.operation" &&
      node.config.connection_alias === previousAlias,
  );
  let alias = previousAlias;
  if (
    !/^[A-Za-z][A-Za-z0-9_-]{0,99}$/.test(alias) ||
    (shared && (definition.connection_bindings[alias] ?? "") !== connectionId)
  ) {
    const stem = `connection_${nodeId.slice(0, 80)}`;
    alias = stem;
    let suffix = 2;
    while (
      Object.hasOwn(definition.connection_bindings, alias) ||
      definition.nodes.some(
        (node) => node.id !== nodeId && node.config.connection_alias === alias,
      )
    )
      alias = `${stem}_${suffix++}`;
  }
  const operations: GraphOperation[] = [
    {
      op: "update_node_config",
      node_id: nodeId,
      changes: { ...changes, connection_alias: alias },
    },
  ];
  if (connectionId)
    operations.push({
      op: "set_connection_binding",
      alias,
      connection_id: connectionId,
    });
  else if (Object.hasOwn(definition.connection_bindings, alias))
    operations.push({ op: "remove_connection_binding", alias });
  if (
    alias !== previousAlias &&
    !shared &&
    Object.hasOwn(definition.connection_bindings, previousAlias)
  )
    operations.push({ op: "remove_connection_binding", alias: previousAlias });
  return operations;
}
