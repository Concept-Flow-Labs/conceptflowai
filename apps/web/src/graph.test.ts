import { describe, expect, it } from "vitest";
import {
  validateWorkflow,
  type WorkflowDefinition,
} from "@conceptflowai/workflow-schema";
import golden from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import {
  applyGraphOperation,
  blankWorkflow,
  connectionOperations,
  createNode,
  diffGraph,
  editorProjection,
  fileInputSchema,
  GraphError,
  graphIssues,
  INSTALLED_NODE_TYPES,
  nodePorts,
  orderedNodes,
  upgradeAggregate,
  type GraphOperation,
  type InstalledNodeType,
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
  const draft = empty();
  draft.input_schema = fileInputSchema();
  return INSTALLED_NODE_TYPES.filter(
    (type) => !["file.read_xlsx", "table.filter"].includes(type),
  ).reduce((definition, type, index) => {
    const node = createNode(type, ids[index]);
    node.config = structuredClone(golden.nodes[index].config);
    return applyGraphOperation(definition, { op: "add_node", node });
  }, draft);
}
function report(): WorkflowDefinition {
  let result = unconnected();
  for (let index = 0; index < ids.length - 1; index++)
    result = operations(
      result,
      connectionOperations(result, ids[index], ids[index + 1]),
    );
  return operations(result, [
    { op: "set_entry_node", node_id: "parse" },
    {
      op: "set_outputs",
      outputs: {
        report: {
          source: "node",
          node_id: "download",
          pointer: "/artifact_id",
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

  it("uses the expanded aggregation contract for new steps while retaining legacy graphs", () => {
    expect(createNode("table.aggregate", "metrics")).toMatchObject({
      type_version: "1.1.0",
      label: "Calculate totals",
    });
    const legacy = structuredClone(golden) as unknown as WorkflowDefinition;
    expect(legacy.nodes[1].type_version).toBe("1.0.0");
    expect(validateWorkflow(legacy).valid).toBe(true);
    expect(graphIssues(legacy)).toEqual([]);
  });

  it("upgrades an authored calculation in place without disturbing graph order or settings", () => {
    const legacy = structuredClone(golden) as unknown as WorkflowDefinition;
    legacy.ui = { positions: { aggregate: { x: 417, y: 39 } }, zoom: 0.7 };
    const upgraded = upgradeAggregate(legacy, "aggregate");
    upgraded.nodes[1].config.group_by = [];
    upgraded.nodes[1].config.metrics = [
      {
        column: "revenue",
        operation: "count_nonempty",
        output: "record_count",
      },
    ];
    const patch = diffGraph(legacy, upgraded);
    expect(patch.operations).toEqual([
      { op: "set_node_version", node_id: "aggregate", type_version: "1.1.0" },
      {
        op: "update_node_config",
        node_id: "aggregate",
        changes: {
          group_by: [],
          metrics: [
            {
              column: "revenue",
              operation: "count_nonempty",
              output: "record_count",
            },
          ],
        },
      },
    ]);
    expect(operations(legacy, patch.operations)).toEqual(upgraded);
    expect(upgraded.nodes.map((item) => item.id)).toEqual(
      legacy.nodes.map((item) => item.id),
    );
    expect(upgraded.edges).toEqual(legacy.edges);
    expect(upgraded.outputs).toEqual(legacy.outputs);
    expect(upgraded.ui).toEqual(legacy.ui);
    expect(upgraded.nodes.filter((item) => item.id !== "aggregate")).toEqual(
      legacy.nodes.filter((item) => item.id !== "aggregate"),
    );
    expect(legacy.nodes[1].type_version).toBe("1.0.0");
    expect(validateWorkflow(upgraded).valid).toBe(true);
  });

  it("refuses unsupported version upgrades and exposes no compatible ports for them", () => {
    const legacy = structuredClone(golden) as unknown as WorkflowDefinition;
    expectCode(() => upgradeAggregate(legacy, "parse"), "UNSUPPORTED_NODE");
    expectCode(
      () =>
        applyGraphOperation(legacy, {
          op: "set_node_version",
          node_id: "aggregate",
          type_version: "9.0.0",
        }),
      "UNSUPPORTED_NODE",
    );
    expectCode(
      () =>
        applyGraphOperation(legacy, {
          op: "set_node_version",
          node_id: "parse",
          type_version: "1.1.0",
        }),
      "UNSUPPORTED_NODE",
    );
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

  it("constructs the complete four-node workflow with shared valid contracts", () => {
    const definition = report();
    expect(validateWorkflow(definition)).toEqual({ valid: true, issues: [] });
    expect(graphIssues(definition)).toEqual([]);
    expect(definition.edges).toEqual(golden.edges);
    expect(definition.outputs).toEqual(golden.outputs);
    expect(definition.entry_node_id).toBe(golden.entry_node_id);
    for (const [index, node] of definition.nodes.entries()) {
      expect(node.type).toBe(golden.nodes[index].type);
      expect(node.inputs).toEqual(
        index === 0
          ? { artifact_id: { source: "input", pointer: "/source_file" } }
          : golden.nodes[index].inputs,
      );
      expect(node.config).toEqual(golden.nodes[index].config);
    }
    const patch = diffGraph(empty(), definition);
    expect(patch.operations.length).toBeLessThanOrEqual(100);
    expect(operations(empty(), patch.operations)).toEqual(definition);
    const lastAdd = patch.operations
      .map((operation) => operation.op)
      .lastIndexOf("add_node");
    const firstConnect = patch.operations.findIndex(
      (operation) => operation.op === "connect_control",
    );
    expect(firstConnect).toBeGreaterThan(lastAdd);
  });

  it("provides only installed node defaults and independent configuration objects", () => {
    expect(INSTALLED_NODE_TYPES).toEqual([
      "file.read_csv",
      "file.read_xlsx",
      "table.filter",
      "table.aggregate",
      "report.render_pdf",
      "artifact.output",
    ]);
    const first = createNode("file.read_csv", "first");
    const second = createNode("file.read_csv", "second");
    (first.config.required_columns as string[]).push("custom");
    expect(second.config.required_columns).toEqual([]);
    expect(
      createNode("file.read_xlsx", "workbook").config.required_columns,
    ).toEqual([]);
    expect(createNode("table.aggregate", "totals").config).toMatchObject({
      group_by: [],
      metrics: [{ column: "", operation: "sum", output: "metric_1" }],
    });
    expect(second.label).toBe("Read CSV");
    expect(createNode("report.render_pdf", "pdf").label).toBe("Create PDF");
    expect(nodePorts(createNode("table.aggregate", "totals"))).toEqual({
      inputs: [{ id: "table_artifact", name: "table_artifact", kind: "table" }],
      outputs: [
        { id: "table_artifact", name: "table_artifact", kind: "table" },
        { id: "metrics", name: "metrics", kind: "metrics" },
      ],
    });
    expectCode(
      () => createNode("http.request" as InstalledNodeType, "network"),
      "UNSUPPORTED_NODE",
    );
    expectCode(() => createNode("file.read_csv", "bad/id"), "INVALID_ID");
  });

  it("projects saved coordinates and canonical port handles without persisting canvas objects", () => {
    const definition = report();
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
      sourceHandle: "metrics",
      targetHandle: "metrics",
    });
    expect(definition).toEqual(before);
    expect(definition.nodes[0]).not.toHaveProperty("position");
    expect(definition.nodes[0]).not.toHaveProperty("selected");
  });

  it("orders accessible steps by entry/control flow, then unreachable document order", () => {
    const definition = report();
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
    const definition = report();
    const before = structuredClone(definition);
    const updated = applyGraphOperation(definition, {
      op: "update_node_config",
      node_id: "parse",
      changes: { max_rows: 12 },
    });
    expect(definition).toEqual(before);
    expect(updated.nodes[0].config.max_rows).toBe(12);
    updated.nodes[0].inputs.artifact_id = {
      source: "literal",
      value: "changed",
    };
    expect(definition.nodes[0].inputs.artifact_id).toEqual(
      before.nodes[0].inputs.artifact_id,
    );
    const reordered = structuredClone(definition);
    reordered.nodes[0].config = {
      max_rows: 10000,
      required_columns: ["region", "product", "revenue"],
    };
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
      "metrics",
      "metrics",
    );
    expect(patch).toEqual([
      {
        op: "set_binding",
        node_id: "pdf",
        input_name: "metrics",
        binding: { source: "node", node_id: "aggregate", pointer: "/metrics" },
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
          "table_artifact",
          "metrics",
        ),
      "INCOMPATIBLE_PORTS",
    );
    expectCode(
      () => connectionOperations(definition, "parse", "pdf"),
      "INCOMPATIBLE_PORTS",
    );
    expectCode(
      () => connectionOperations(definition, "pdf", "aggregate"),
      "INCOMPATIBLE_PORTS",
    );
    expect(definition.edges).toEqual([]);
    expect(definition.nodes[2].inputs).toEqual({});
  });

  it("rejects duplicate edges, occupied incoming/outgoing ports and unknown nodes", () => {
    let definition = unconnected();
    definition = applyGraphOperation(definition, {
      op: "add_node",
      node: createNode("file.read_csv", "parse2"),
    });
    definition = applyGraphOperation(definition, {
      op: "add_node",
      node: createNode("table.aggregate", "aggregate2"),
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

  it("chains typed aggregation tables while rejecting metrics on the table input", () => {
    let definition = unconnected();
    definition = applyGraphOperation(definition, {
      op: "add_node",
      node: createNode("table.aggregate", "second"),
    });
    definition = applyGraphOperation(definition, {
      op: "update_node_config",
      node_id: "second",
      changes: {
        metrics: [
          {
            column: "revenue_total",
            operation: "sum",
            output: "revenue_final",
          },
        ],
      },
    });
    definition = operations(
      definition,
      connectionOperations(definition, "parse", "aggregate"),
    );
    expectCode(
      () =>
        connectionOperations(
          definition,
          "aggregate",
          "second",
          "metrics",
          "table_artifact",
        ),
      "INCOMPATIBLE_PORTS",
    );
    definition = operations(
      definition,
      connectionOperations(
        definition,
        "aggregate",
        "second",
        "table_artifact",
        "table_artifact",
      ),
    );
    definition = operations(
      definition,
      connectionOperations(definition, "second", "pdf", "metrics", "metrics"),
    );
    definition = operations(
      definition,
      connectionOperations(definition, "pdf", "download"),
    );
    definition = operations(definition, [
      { op: "set_entry_node", node_id: "parse" },
      {
        op: "set_outputs",
        outputs: {
          report: {
            source: "node",
            node_id: "download",
            pointer: "/artifact_id",
          },
        },
      },
    ]);
    expect(validateWorkflow(definition).valid).toBe(true);
    expect(graphIssues(definition)).toEqual([]);
    expect(editorProjection(definition).edges[1]).toMatchObject({
      source: "aggregate",
      target: "second",
      sourceHandle: "table_artifact",
      targetHandle: "table_artifact",
    });
    expect(
      operations(empty(), diffGraph(empty(), definition).operations),
    ).toEqual(definition);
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
    const definition = report();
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
    const definition = report();
    const changed = applyGraphOperation(definition, {
      op: "remove_node",
      node_id: "aggregate",
    });
    expect(changed.edges).toEqual([
      { from: "pdf", port: "success", to: "download" },
    ]);
    expect(changed.nodes[1].inputs.metrics).toEqual(
      definition.nodes[2].inputs.metrics,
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
    const original = report();
    let changed = applyGraphOperation(original, {
      op: "remove_node",
      node_id: "aggregate",
    });
    const replacement = createNode("table.aggregate", "replacement");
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
    const onlyRewired = report();
    onlyRewired.edges[0] = { from: "parse", port: "success", to: "aggregate" };
    // Existing canonical disconnect/reconnect remains a no-op when final IR is unchanged.
    expect(diffGraph(original, onlyRewired).operations).toEqual([]);
  });

  it("rebuilds a suffix when clearing bindings/config keys, changing labels or reordering nodes", () => {
    const original = report();
    const changed = structuredClone(original);
    changed.nodes[1].label = "Revised totals";
    delete changed.nodes[1].inputs.table_artifact;
    delete changed.nodes[1].config.preview_rows;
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
    const original = report();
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
    const original = report();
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
    const original = report();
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
    const saved = report();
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
    const saved = report();
    expect(() => diffGraph(saved, { ...saved, ...change })).toThrow(GraphError);
  });

  it("preserves incomplete configuration for server publication validation", () => {
    const original = report();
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
      const original = report();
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
      createNode("file.read_csv", `parse${index}`),
    );
    expect(diffGraph(original, current).operations).toHaveLength(100);
    current.name = "One more operation";
    expectCode(() => diffGraph(original, current), "OPERATION_LIMIT_EXCEEDED");
    expectCode(
      () =>
        applyGraphOperation(current, {
          op: "add_node",
          node: createNode("file.read_csv", "extra"),
        }),
      "NODE_LIMIT_EXCEEDED",
    );
    expectCode(
      () =>
        applyGraphOperation(report(), {
          op: "add_node",
          node: createNode("file.read_csv", "parse"),
        }),
      "DUPLICATE_NODE",
    );
  });

  it.each([Number.NaN, Number.POSITIVE_INFINITY, undefined, BigInt(1)])(
    "rejects non-JSON settings: %s",
    (value) => {
      expectCode(
        () =>
          applyGraphOperation(report(), {
            op: "update_node_config",
            node_id: "parse",
            changes: { max_rows: value },
          }),
        "INVALID_JSON",
      );
    },
  );

  it("rejects cycles, oversized documents and malformed bindings without changing the draft", () => {
    const original = report();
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
          input_name: "artifact_id",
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
    expect(original).toEqual(report());
  });
});
