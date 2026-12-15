import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  emptyObjectSchema,
  isObject,
  schemaValid,
  schemaAtPointer,
  schemasCompatible,
} from "./functionSchemas";
import {
  aiNodeOutputTokens,
  applyGraphOperation,
  createNode,
  branchNode,
  joinNodeType,
  mergeNodeType,
  mergeRoute,
  editorProjection,
  fieldMappingNodeType,
  GraphError,
  orderedNodes,
  type GraphOperation,
  type InstalledNodeType,
  jsonNode,
  jsonWorkflowNode,
  matchingFields,
  valueSchema,
} from "./graph";

export function removeNodeOperations(
  definition: WorkflowDefinition,
  id: string,
): GraphOperation[] {
  const selected = definition.nodes.find((node) => node.id === id);
  const removal: GraphOperation[] = definition.edges
    .filter((edge) => edge.from === id)
    .flatMap((edge) => mergeBindingRemoval(definition, edge));
  removal.push({ op: "remove_node", node_id: id });
  if (selected && jsonNode(selected.type)) {
    const requirements = definition.ui?.action_requirements;
    if (isObject(requirements) && Object.hasOwn(requirements, id)) {
      const next = { ...requirements };
      delete next[id];
      removal.push({
        op: "set_layout",
        ui: { ...definition.ui, action_requirements: next },
      });
    }
    const incoming = definition.edges.find((edge) => edge.to === id);
    const previous = definition.nodes.find(
      (node) => node.id === incoming?.from,
    );
    const next = definition.nodes.find((node) =>
      definition.edges.some((edge) => edge.from === id && edge.to === node.id),
    );
    if (next && definition.entry_node_id === id) {
      removal.push({ op: "set_entry_node", node_id: next.id });
      if (jsonNode(next.type) && selected.inputs.value?.source === "input")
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
      jsonNode(previous.type) &&
      jsonNode(next.type) &&
      schemasCompatible(valueSchema(previous), next.config.input_schema)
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
  if (
    selected &&
    (branchNode(selected.type) ||
      selected.type === mergeNodeType ||
      selected.type === joinNodeType)
  ) {
    const outputs = Object.fromEntries(
      Object.entries(definition.outputs).filter(
        ([, binding]) => binding.source !== "node" || binding.node_id !== id,
      ),
    );
    removal.push({ op: "set_outputs", outputs });
  }
  if (selected?.type === mergeNodeType) {
    const branch = definition.nodes.find(
      (step) => step.id === selected.config.branch_node_id,
    );
    if (branch?.config.merge_node_id === id)
      removal.push({
        op: "update_node_config",
        node_id: branch.id,
        changes: { merge_node_id: null },
      });
  }

  return removal;
}

function mergeBindingRemoval(
  definition: WorkflowDefinition,
  edge: WorkflowDefinition["edges"][number],
): GraphOperation[] {
  const target = definition.nodes.find((step) => step.id === edge.to);
  if (target?.type !== mergeNodeType) return [];
  const port = mergeRoute(definition, target, edge.from, edge.port);
  return port
    ? [
        {
          op: "remove_binding",
          node_id: target.id,
          input_name: port + "_value",
        },
      ]
    : [];
}

export function disconnectEdgeOperations(
  definition: WorkflowDefinition,
  edge: WorkflowDefinition["edges"][number],
): GraphOperation[] {
  return [
    ...mergeBindingRemoval(definition, edge),
    {
      op: "disconnect_control",
      from_node_id: edge.from,
      to_node_id: edge.to,
      port: edge.port,
    },
  ];
}

export function mergeConfigurationOperations(
  definition: WorkflowDefinition,
  mergeId: string,
  branchId: string,
  schema?: Record<string, unknown>,
): GraphOperation[] {
  const merge = definition.nodes.find((step) => step.id === mergeId);
  const branch = definition.nodes.find((step) => step.id === branchId);
  if (
    merge?.type !== mergeNodeType ||
    !branch ||
    !branchNode(branch.type) ||
    (branch.config.merge_node_id && branch.config.merge_node_id !== mergeId)
  )
    throw new GraphError(
      "INVALID_MERGE",
      "Choose an unpaired Conditional or Multi-Conditions Node.",
    );
  const previous = definition.nodes.find(
    (step) => step.id === merge.config.branch_node_id,
  );
  const operations: GraphOperation[] = [];
  if (previous?.id !== branchId) {
    if (definition.edges.some((edge) => edge.to === mergeId))
      throw new GraphError(
        "INVALID_MERGE",
        "Disconnect the incoming routes before changing the paired branch.",
      );
    if (previous?.config.merge_node_id === mergeId)
      operations.push({
        op: "update_node_config",
        node_id: previous.id,
        changes: { merge_node_id: null },
      });
    operations.push(
      ...Object.keys(merge.inputs).map((name): GraphOperation => ({
        op: "remove_binding",
        node_id: mergeId,
        input_name: name,
      })),
    );
  }
  operations.push(
    {
      op: "update_node_config",
      node_id: branchId,
      changes: { merge_node_id: mergeId },
    },
    {
      op: "update_node_config",
      node_id: mergeId,
      changes: {
        branch_node_id: branchId,
        ...(schema && { value_schema: schema }),
      },
    },
  );
  return operations;
}
export function applyCanvasOperations(
  definition: WorkflowDefinition,
  operations: GraphOperation[],
): WorkflowDefinition {
  const updated = operations.reduce((current, operation) => {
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
  if (!updated.nodes.some((node) => node.type === fieldMappingNodeType))
    return updated;
  const byId = new Map(updated.nodes.map((node) => [node.id, node]));
  for (const step of orderedNodes(updated)) {
    if (step.type !== fieldMappingNodeType) continue;
    const binding = step.inputs.value;
    const producer =
      binding?.source === "node" ? byId.get(binding.node_id) : undefined;
    const output = producer && valueSchema(producer);
    const input =
      binding?.source === "input"
        ? schemaAtPointer(updated.input_schema, binding.pointer)
        : binding?.source === "node" && schemaValid(output)
          ? schemaAtPointer(
              {
                type: "object",
                properties: { value: output },
                required: ["value"],
                additionalProperties: false,
              },
              binding.pointer,
            )
          : null;
    if (
      input &&
      JSON.stringify(input) !== JSON.stringify(step.config.input_schema)
    )
      byId.set(step.id, {
        ...step,
        config: { ...step.config, input_schema: input },
      });
  }
  return {
    ...updated,
    nodes: updated.nodes.map((step) => byId.get(step.id) ?? step),
  };
}

export function addNodeOperations(
  definition: WorkflowDefinition,
  type: InstalledNodeType,
  id: string,
  position?: { x: number; y: number },
): GraphOperation[] {
  const step = createNode(type, id);
  const operations: GraphOperation[] = [{ op: "add_node", node: step }];
  const parallel = definition.policy.execution_profile === "dag.v1";
  const branching =
    parallel || definition.nodes.some((node) => branchNode(node.type));
  const previous =
    !branching && jsonWorkflowNode(type)
      ? orderedNodes(definition).at(-1)
      : undefined;
  if (type === mergeNodeType) {
    const candidates = definition.nodes.filter(
      (node) => branchNode(node.type) && !node.config.merge_node_id,
    );
    if (candidates.length === 1)
      operations.push(
        ...mergeConfigurationOperations(
          { ...definition, nodes: [...definition.nodes, step] },
          id,
          candidates[0].id,
        ),
      );
  }
  if (type === joinNodeType && !parallel)
    operations.push({
      op: "set_policy",
      policy: {
        ...definition.policy,
        execution_profile: "dag.v1",
        max_parallel_steps: 4,
      },
    });
  if (branchNode(type)) {
    if (previous)
      operations.push({
        op: "connect_control",
        from_node_id: previous.id,
        to_node_id: id,
        port: "success",
      });
    if (!Object.keys(definition.outputs).length)
      operations.push({
        op: "set_outputs",
        outputs: {
          result: { source: "node", node_id: id, pointer: "/selected_port" },
        },
      });
  }
  if (jsonNode(type)) {
    const added = operations[0];
    if (added.op === "add_node") {
      const addedNode = added.node as WorkflowDefinition["nodes"][number];
      addedNode.inputs = {
        value: previous
          ? { source: "node", node_id: previous.id, pointer: "/value" }
          : { source: "input", pointer: "" },
      };
      const schema =
        (previous && valueSchema(previous)) ??
        (schemaValid(definition.input_schema)
          ? definition.input_schema
          : emptyObjectSchema);
      if (type === "python.function")
        addedNode.config = {
          ...addedNode.config,
          input_schema: structuredClone(schema),
          output_schema: structuredClone(schema),
        };
      if (type === fieldMappingNodeType)
        addedNode.config.input_schema = structuredClone(schema);
      if (
        type === "ai.analyze" &&
        (previous ||
          (schemaValid(definition.input_schema) &&
            Object.keys(definition.input_schema.properties ?? {}).length > 0))
      )
        addedNode.config.input_schema = structuredClone(schema);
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
          max_attempts: parallel ? definition.policy.max_attempts : 1,
          max_ai_tokens:
            type === "ai.analyze"
              ? Math.max(
                  definition.policy.max_ai_tokens,
                  (definition.nodes.filter((node) => node.type === "ai.analyze")
                    .length +
                    1) *
                    aiNodeOutputTokens,
                )
              : definition.policy.max_ai_tokens,
          max_external_actions:
            type === "connector.operation"
              ? Math.max(10, definition.policy.max_external_actions)
              : definition.policy.max_external_actions,
        },
      });
      if (previous)
        operations.push({
          op: "connect_control",
          from_node_id: previous.id,
          to_node_id: id,
          port: "success",
        });
      if (!branching)
        operations.push({
          op: "set_outputs",
          outputs: {
            result: { source: "node", node_id: id, pointer: "/value" },
          },
        });
    }
  }
  if (
    !definition.nodes.length &&
    type !== mergeNodeType &&
    type !== joinNodeType
  )
    operations.push({ op: "set_entry_node", node_id: id });
  const positions = Object.fromEntries(
    editorProjection(definition).nodes.map((node) => [node.id, node.position]),
  );
  positions[id] =
    position ??
    (previous
      ? {
          x: positions[previous.id].x + 390,
          y: positions[previous.id].y,
        }
      : branching
        ? {
            x:
              Math.max(
                60,
                ...Object.values(positions).map((point) => point.x),
              ) + 390,
            y: 60,
          }
        : {
            x: 60 + (definition.nodes.length % 3) * 280,
            y: 60 + Math.floor(definition.nodes.length / 3) * 200,
          });
  operations.push({ op: "set_layout", ui: { ...definition.ui, positions } });
  return operations;
}

/** Insert a mapping or editable Action between an incompatible pair of JSON ports. */
export function connectionAdapterOperations(
  definition: WorkflowDefinition,
  fromId: string,
  toId: string,
  actionId: string,
  mode: "action" | "fields" = "action",
): GraphOperation[] {
  const from = definition.nodes.find((node) => node.id === fromId);
  const to = definition.nodes.find((node) => node.id === toId);
  const binding = to?.inputs.value;
  const output = from && valueSchema(from);
  if (
    !from ||
    !to ||
    !jsonNode(from.type) ||
    !jsonNode(to.type) ||
    binding?.source !== "node" ||
    binding.node_id !== fromId ||
    binding.pointer !== "/value" ||
    !definition.edges.some(
      (edge) => edge.from === fromId && edge.to === toId,
    ) ||
    !schemaValid(output) ||
    !schemaValid(to.config.input_schema) ||
    schemasCompatible(output, to.config.input_schema)
  )
    return [];
  const action = createNode(
    mode === "fields" ? fieldMappingNodeType : "python.function",
    actionId,
  );
  const fields =
    mode === "fields" ? matchingFields(output, to.config.input_schema) : [];
  if (mode === "fields" && !fields.length) return [];
  if (mode === "fields") action.config.fields = fields;
  else {
    action.label = "Adapt connection data";
    action.config.output_schema = structuredClone(to.config.input_schema);
  }
  action.config.input_schema = structuredClone(output);
  action.inputs.value = binding;
  const bridge = {
    source: "node",
    node_id: actionId,
    pointer: "/value",
  } as const;
  const positions = Object.fromEntries(
    editorProjection(definition).nodes.map((node) => [node.id, node.position]),
  );
  const start = positions[fromId],
    end = positions[toId];
  positions[actionId] = {
    x: (start.x + end.x) / 2,
    y: Math.min(start.y, end.y) - 230,
  };
  return [
    {
      op: "disconnect_control",
      from_node_id: fromId,
      to_node_id: toId,
      port: "success",
    },
    { op: "add_node", node: action },
    { op: "set_binding", node_id: toId, input_name: "value", binding: bridge },
    {
      op: "connect_control",
      from_node_id: fromId,
      to_node_id: actionId,
      port: "success",
    },
    {
      op: "connect_control",
      from_node_id: actionId,
      to_node_id: toId,
      port: "success",
    },
    { op: "set_layout", ui: { ...definition.ui, positions } },
  ];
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
