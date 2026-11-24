import { describe, expect, it } from "vitest";
import {
  validateWorkflow,
  type WorkflowDefinition,
} from "@conceptflowai/workflow-schema";
import {
  applyGraphOperation,
  blankWorkflow,
  connectionOperations,
  createNode,
  diffGraph,
  editorProjection,
  GraphError,
  graphIssues,
  orderedNodes,
  type GraphOperation,
} from "./graph";

const ids = ["parse", "aggregate", "pdf", "download"];
function operations(
  definition: WorkflowDefinition,
  items: GraphOperation[],
): WorkflowDefinition {
  return items.reduce(applyGraphOperation, definition);
}
function empty(): WorkflowDefinition {
  return blankWorkflow("wf_graph_fixture", "Sales report");
}
function unconnected(): WorkflowDefinition {
  return ids.reduce(
    (definition, id) =>
      applyGraphOperation(definition, {
        op: "add_node",
        node: {
          ...createNode("python.function", id),
          config: {
            ...createNode("python.function", id).config,
            source: "def main(inputs): return inputs",
            approved_source_hash: "a".repeat(64),
          },
          inputs:
            id === ids[0] ? { value: { source: "input", pointer: "" } } : {},
        },
      }),
    empty(),
  );
}
function linearWorkflow(): WorkflowDefinition {
  let result = unconnected();
  for (let index = 0; index < ids.length - 1; index++)
    result = operations(
      result,
      connectionOperations(result, ids[index], ids[index + 1]),
    );
  result.policy.max_attempts = 1;
  return operations(result, [
    { op: "set_entry_node", node_id: "parse" },
    {
      op: "set_outputs",
      outputs: {
        report: {
          source: "node",
          node_id: "download",
          pointer: "/value",
        },
      },
    },
  ]);
}
function expectCode(action: () => unknown, code: string): void {
  try {
    action();
  } catch (error) {
    expect(error).toBeInstanceOf(GraphError);
    expect((error as GraphError).code).toBe(code);
    return;
  }
  throw new Error(`Expected GraphError ${code}`);
}

describe("canonical graphical authoring", () => {
  it("updates the Action name used to connect steps while keeping its ID and order", () => {
    const draft = operations(empty(), [
      { op: "add_node", node: createNode("python.function", "first") },
      { op: "add_node", node: createNode("python.function", "next") },
    ]);
    const connected = operations(
      draft,
      connectionOperations(draft, "first", "next"),
    );
    const update: GraphOperation = {
      op: "update_node_config",
      node_id: "first",
      changes: {},
      label: "Clean input rows",
    };
    const named = applyGraphOperation(connected, update);

    expect(diffGraph(connected, named).operations).toEqual([update]);
    expect(orderedNodes(named)[0]).toMatchObject({
      id: "first",
      label: "Clean input rows",
    });
    expect(named.nodes[1]).toEqual(connected.nodes[1]);
    expect(named.edges).toEqual(connected.edges);
  });
  it("starts an incomplete blank draft without assuming an input type", () => {
    const definition = empty();
    expect(definition.nodes).toEqual([]);
    expect(definition.edges).toEqual([]);
    expect(definition.outputs).toEqual({});
    expect(definition.entry_node_id).toBe("");
    expect(definition.input_schema).toEqual({
      type: "object",
      properties: {},
      required: [],
      additionalProperties: false,
    });
    expect(validateWorkflow(definition).valid).toBe(false);
    expect(graphIssues(definition).map((issue) => issue.code)).toEqual([
      "EMPTY_GRAPH",
      "INVALID_ENTRY",
      "MISSING_OUTPUT",
    ]);
  });

  it("projects saved coordinates and canonical port handles without persisting canvas objects", () => {
    const definition = linearWorkflow();
    definition.ui = {
      positions: { parse: { x: 16, y: 32 }, aggregate: { x: "invalid", y: 0 } },
      zoom: 0.75,
    };
    const before = structuredClone(definition);
    const projection = editorProjection(definition);
    expect(projection.nodes[0].position).toEqual({ x: 16, y: 32 });
    expect(projection.nodes[1].position).toEqual({ x: 280, y: 60 });
    expect(projection.edges[1]).toMatchObject({
      source: "aggregate",
      target: "pdf",
      sourceHandle: "value",
      targetHandle: "value",
    });
    expect(definition).toEqual(before);
    expect(definition.nodes[0]).not.toHaveProperty("position");
    expect(definition.nodes[0]).not.toHaveProperty("selected");
  });

  it("orders accessible steps by entry/control flow, then unreachable document order", () => {
    const definition = linearWorkflow();
    definition.nodes.reverse();
    expect(orderedNodes(definition).map((item) => item.id)).toEqual(ids);
    definition.edges = [
      { from: "parse", port: "success", to: "aggregate" },
      { from: "aggregate", port: "success", to: "parse" },
    ];
    expect(orderedNodes(definition).map((item) => item.id)).toEqual([
      "parse",
      "aggregate",
      "download",
      "pdf",
    ]);
    definition.entry_node_id = "missing";
    expect(orderedNodes(definition).map((item) => item.id)).toEqual([
      "download",
      "pdf",
      "aggregate",
      "parse",
    ]);
  });

  it("applies edits immutably and emits no patch for unchanged or reordered object keys", () => {
    const definition = linearWorkflow();
    const before = structuredClone(definition);
    const updated = applyGraphOperation(definition, {
      op: "update_node_config",
      node_id: "parse",
      changes: { max_rows: 12 },
    });
    expect(definition).toEqual(before);
    expect(updated.nodes[0].config.max_rows).toBe(12);
    updated.nodes[0].inputs.value = {
      source: "literal",
      value: "changed",
    };
    expect(definition.nodes[0].inputs.value).toEqual(
      before.nodes[0].inputs.value,
    );
    const reordered = structuredClone(definition);
    reordered.nodes[0].config = Object.fromEntries(
      Object.entries(reordered.nodes[0].config).reverse(),
    );
    expect(diffGraph(definition, reordered)).toEqual({ operations: [] });
  });
});

describe("typed linear connections", () => {
  it("changes the data binding and control flow together with exact dragged handles", () => {
    const definition = unconnected();
    const patch = connectionOperations(
      definition,
      "aggregate",
      "pdf",
      "value",
      "value",
    );
    expect(patch).toEqual([
      {
        op: "set_binding",
        node_id: "pdf",
        input_name: "value",
        binding: { source: "node", node_id: "aggregate", pointer: "/value" },
      },
      {
        op: "connect_control",
        from_node_id: "aggregate",
        port: "success",
        to_node_id: "pdf",
      },
    ]);
    expectCode(
      () =>
        connectionOperations(
          definition,
          "aggregate",
          "pdf",
          "unknown",
          "value",
        ),
      "INCOMPATIBLE_PORTS",
    );
    expect(definition.edges).toEqual([]);
    expect(definition.nodes[2].inputs).toEqual({});
  });

  it("rejects duplicate edges, occupied incoming/outgoing ports and unknown nodes", () => {
    let definition = unconnected();
    definition = applyGraphOperation(definition, {
      op: "add_node",
      node: createNode("python.function", "parse2"),
    });
    definition = applyGraphOperation(definition, {
      op: "add_node",
      node: createNode("python.function", "aggregate2"),
    });
    definition = operations(
      definition,
      connectionOperations(definition, "parse", "aggregate"),
    );
    expectCode(
      () => connectionOperations(definition, "parse", "aggregate"),
      "EDGE_EXISTS",
    );
    expectCode(
      () => connectionOperations(definition, "parse2", "aggregate"),
      "MULTIPLE_INPUTS",
    );
    expectCode(
      () => connectionOperations(definition, "parse", "aggregate2"),
      "MULTIPLE_OUTPUTS",
    );
    expectCode(
      () => connectionOperations(definition, "missing", "aggregate2"),
      "UNKNOWN_NODE",
    );
    expectCode(
      () =>
        applyGraphOperation(definition, {
          op: "connect_control",
          from_node_id: "aggregate",
          to_node_id: "pdf",
          port: "failure",
        }),
      "INVALID_PORT",
    );
  });

  it("rejects self loops and cycles even in a previously incomplete imported graph", () => {
    const definition = unconnected();
    expectCode(
      () => connectionOperations(definition, "parse", "parse"),
      "CYCLE",
    );
    definition.edges.push({ from: "aggregate", port: "success", to: "parse" });
    expectCode(
      () => connectionOperations(definition, "parse", "aggregate"),
      "CYCLE",
    );
    definition.edges.push({ from: "parse", port: "success", to: "aggregate" });
    expect(
      graphIssues(definition).some((issue) => issue.code === "CYCLE"),
    ).toBe(true);
  });

  it("disconnects control while keeping the data reference as a visible repair blocker", () => {
    const definition = linearWorkflow();
    const changed = applyGraphOperation(definition, {
      op: "disconnect_control",
      from_node_id: "parse",
      port: "success",
      to_node_id: "aggregate",
    });
    expect(changed.nodes[1].inputs).toEqual(definition.nodes[1].inputs);
    expect(graphIssues(changed)).toContainEqual(
      expect.objectContaining({
        code: "DISCONNECTED_BINDING",
        nodeId: "aggregate",
      }),
    );
    expect(diffGraph(definition, changed).operations).toEqual([
      {
        op: "disconnect_control",
        from_node_id: "parse",
        port: "success",
        to_node_id: "aggregate",
      },
    ]);
    expectCode(
      () =>
        applyGraphOperation(changed, {
          op: "disconnect_control",
          from_node_id: "parse",
          port: "success",
          to_node_id: "aggregate",
        }),
      "UNKNOWN_EDGE",
    );
    const reconnected = operations(
      changed,
      connectionOperations(changed, "parse", "aggregate"),
    );
    expect(reconnected.edges).toEqual([...changed.edges, definition.edges[0]]);
    expect(
      operations(definition, diffGraph(definition, reconnected).operations),
    ).toEqual(reconnected);
    expect(graphIssues(reconnected)).toEqual([]);
  });
});

describe("canonical patch repair and bounds", () => {
  it("deletes only nodes and incident edges, exposing dangling input, entry and output references", () => {
    const definition = linearWorkflow();
    const changed = applyGraphOperation(definition, {
      op: "remove_node",
      node_id: "aggregate",
    });
    expect(changed.edges).toEqual([
      { from: "pdf", port: "success", to: "download" },
    ]);
    expect(changed.nodes[1].inputs.value).toEqual(
      definition.nodes[2].inputs.value,
    );
    expect(graphIssues(changed)).toContainEqual(
      expect.objectContaining({ code: "DANGLING_BINDING", nodeId: "pdf" }),
    );
    expect(
      operations(definition, diffGraph(definition, changed).operations),
    ).toEqual(changed);
    const noEntry = applyGraphOperation(definition, {
      op: "remove_node",
      node_id: "parse",
    });
    expect(noEntry.entry_node_id).toBe("parse");
    expect(
      graphIssues(noEntry).some((issue) => issue.code === "INVALID_ENTRY"),
    ).toBe(true);
    const noOutput = applyGraphOperation(definition, {
      op: "remove_node",
      node_id: "download",
    });
    expect(noOutput.outputs).toEqual(definition.outputs);
    expect(graphIssues(noOutput)).toContainEqual(
      expect.objectContaining({ code: "DANGLING_BINDING", nodeId: undefined }),
    );
  });

  it("reconnects a replacement producer and orders disconnects before new control edges", () => {
    const original = linearWorkflow();
    let changed = applyGraphOperation(original, {
      op: "remove_node",
      node_id: "aggregate",
    });
    const replacement = createNode("python.function", "replacement");
    replacement.config = structuredClone(original.nodes[1].config);
    changed = applyGraphOperation(changed, {
      op: "add_node",
      node: replacement,
    });
    changed = operations(
      changed,
      connectionOperations(changed, "parse", "replacement"),
    );
    changed = operations(
      changed,
      connectionOperations(changed, "replacement", "pdf"),
    );
    expect(graphIssues(changed)).toEqual([]);
    expect(validateWorkflow(changed).valid).toBe(true);
    expect(
      operations(original, diffGraph(original, changed).operations),
    ).toEqual(changed);
    const onlyRewired = linearWorkflow();
    onlyRewired.edges[0] = { from: "parse", port: "success", to: "aggregate" };
    // Existing canonical disconnect/reconnect remains a no-op when final IR is unchanged.
    expect(diffGraph(original, onlyRewired).operations).toEqual([]);
  });

  it("rebuilds a suffix when clearing bindings/config keys, changing labels or reordering nodes", () => {
    const original = linearWorkflow();
    const changed = structuredClone(original);
    changed.nodes[1].label = "Revised totals";
    delete changed.nodes[1].inputs.value;
    delete changed.nodes[1].config.source;
    const patch = diffGraph(original, changed);
    expect(patch.operations).toContainEqual({
      op: "remove_node",
      node_id: "aggregate",
    });
    expect(patch.operations).toContainEqual(
      expect.objectContaining({ op: "add_node", node: changed.nodes[1] }),
    );
    expect(operations(original, patch.operations)).toEqual(changed);
    expect(graphIssues(changed)).toContainEqual(
      expect.objectContaining({ code: "MISSING_BINDING", nodeId: "aggregate" }),
    );
    const reordered = structuredClone(original);
    reordered.nodes = [
      original.nodes[2],
      original.nodes[0],
      original.nodes[1],
      original.nodes[3],
    ];
    expect(
      operations(original, diffGraph(original, reordered).operations),
    ).toEqual(reordered);
  });

  it("preserves every node and edge permutation through the append-based API", () => {
    const original = linearWorkflow();
    const permutations = <T>(values: T[]): T[][] =>
      values.length
        ? values.flatMap((value, index) =>
            permutations(values.filter((_, ordinal) => ordinal !== index)).map(
              (tail) => [value, ...tail],
            ),
          )
        : [[]];
    for (const nodes of permutations(original.nodes))
      for (const edges of permutations(original.edges)) {
        const current = { ...original, nodes, edges };
        expect(
          operations(original, diffGraph(original, current).operations),
        ).toEqual(current);
      }
  });

  it("keeps layout under ui and emits only set_layout for a drag", () => {
    const original = linearWorkflow();
    const moved = applyGraphOperation(original, {
      op: "set_layout",
      ui: { positions: { parse: { x: 15, y: 30 } }, zoom: 1.25 },
    });
    expect(diffGraph(original, moved).operations).toEqual([
      { op: "set_layout", ui: moved.ui },
    ]);
    const { ui: ignored, ...semantic } = moved;
    expect(ignored).toEqual(moved.ui);
    expect(semantic).toEqual(original);
  });

  it("combines metadata, input schema, config, policy, entry and output updates using API operations", () => {
    const original = linearWorkflow();
    const changes: GraphOperation[] = [
      {
        op: "set_metadata",
        name: "Updated report",
        description: "Edited visually",
      },
      {
        op: "update_node_config",
        node_id: "aggregate",
        changes: { group_by: ["product"], preview_rows: 0 },
      },
      {
        op: "set_input_schema",
        schema: {
          type: "object",
          properties: { sales_file: { type: "string" } },
          required: ["sales_file"],
          additionalProperties: false,
        },
      },
      { op: "set_policy", policy: { ...original.policy, max_attempts: 2 } },
      { op: "set_entry_node", node_id: "aggregate" },
      { op: "set_outputs", outputs: {} },
    ];
    const current = operations(original, changes);
    const patch = diffGraph(original, current);
    expect(new Set(patch.operations.map((operation) => operation.op))).toEqual(
      new Set(changes.map((operation) => operation.op)),
    );
    expect(operations(original, patch.operations)).toEqual(current);
    expect(current.nodes[1].config.preview_rows).toBe(0);
    expect(
      graphIssues(current).some((issue) => issue.code === "MISSING_OUTPUT"),
    ).toBe(true);
  });

  it("saves a renamed draft with an empty description without changing its steps", () => {
    const saved = linearWorkflow();
    const edited = { ...saved, name: "Revised workflow", description: "" };
    const patch = diffGraph(saved, edited);
    expect(patch.operations).toEqual([
      { op: "set_metadata", name: edited.name, description: "" },
    ]);
    expect(operations(saved, patch.operations)).toEqual(edited);
    expect(saved.name).not.toBe(edited.name);
  });

  it.each([
    { name: "" },
    { name: "   " },
    { name: "x".repeat(201) },
    { description: "x".repeat(2001) },
  ])("rejects an invalid metadata edit before save", (change) => {
    const saved = linearWorkflow();
    expect(() => diffGraph(saved, { ...saved, ...change })).toThrow(GraphError);
  });

  it("preserves incomplete configuration for server publication validation", () => {
    const original = linearWorkflow();
    original.nodes[1].type_version = "1.0.0";
    const current = applyGraphOperation(original, {
      op: "update_node_config",
      node_id: "aggregate",
      changes: { group_by: [] },
    });
    expect(current.nodes[1].config.group_by).toEqual([]);
    expect(validateWorkflow(current).valid).toBe(false);
    expect(
      operations(original, diffGraph(original, current).operations),
    ).toEqual(current);
  });

  it.each(["workflow_id", "revision", "graph_schema_version"] as const)(
    "rejects changes outside patch authority: %s",
    (field) => {
      const original = linearWorkflow();
      const changed = structuredClone(original);
      Object.assign(changed, {
        [field]: field === "revision" ? 9 : "different",
      });
      expectCode(() => diffGraph(original, changed), "IMMUTABLE_CHANGE");
    },
  );

  it("limits save batches to 100 operations and nodes to 100", () => {
    const original = empty();
    const current = structuredClone(original);
    current.nodes = Array.from({ length: 100 }, (_, index) =>
      createNode("python.function", `parse${index}`),
    );
    expect(diffGraph(original, current).operations).toHaveLength(100);
    current.name = "One more operation";
    expectCode(() => diffGraph(original, current), "OPERATION_LIMIT_EXCEEDED");
    expectCode(
      () =>
        applyGraphOperation(current, {
          op: "add_node",
          node: createNode("python.function", "extra"),
        }),
      "NODE_LIMIT_EXCEEDED",
    );
    expectCode(
      () =>
        applyGraphOperation(linearWorkflow(), {
          op: "add_node",
          node: createNode("python.function", "parse"),
        }),
      "DUPLICATE_NODE",
    );
  });

  it.each([Number.NaN, Number.POSITIVE_INFINITY, undefined, BigInt(1)])(
    "rejects non-JSON settings: %s",
    (value) => {
      expectCode(
        () =>
          applyGraphOperation(linearWorkflow(), {
            op: "update_node_config",
            node_id: "parse",
            changes: { max_rows: value },
          }),
        "INVALID_JSON",
      );
    },
  );

  it("rejects cycles, oversized documents and malformed bindings without changing the draft", () => {
    const original = linearWorkflow();
    const cyclic: Record<string, unknown> = {};
    cyclic.self = cyclic;
    expectCode(
      () =>
        applyGraphOperation(original, {
          op: "update_node_config",
          node_id: "parse",
          changes: cyclic,
        }),
      "INVALID_JSON",
    );
    expectCode(
      () =>
        applyGraphOperation(original, {
          op: "set_layout",
          ui: { padding: "x".repeat(1_048_576) },
        }),
      "DOCUMENT_LIMIT_EXCEEDED",
    );
    expectCode(
      () =>
        applyGraphOperation(original, {
          op: "set_binding",
          node_id: "parse",
          input_name: "value",
          binding: { source: "node", node_id: "pdf", pointer: "/bad~escape" },
        }),
      "INVALID_BINDING",
    );
    expectCode(
      () =>
        applyGraphOperation(original, {
          op: "set_binding",
          node_id: "parse",
          input_name: "unknown",
          binding: { source: "literal", value: "x" },
        }),
      "INVALID_BINDING",
    );
    expect(original).toEqual(linearWorkflow());
  });
});
