import { describe, expect, it } from "vitest";
import {
  addNodeOperations,
  applyCanvasOperations,
  connectionAdapterOperations,
} from "./graphCommands";
import {
  applyGraphOperation,
  blankWorkflow,
  connectionOperations,
  createNode,
  diffGraph,
  fieldMappingNodeType,
  graphIssues,
  joinNodeType,
  matchingFields,
  valueSchema,
} from "./graph";

const record = (properties: Record<string, { type: string }>) => ({
  type: "object",
  properties,
  required: Object.keys(properties),
  additionalProperties: false,
});

it("builds parallel paths and a Join through canvas operations", () => {
  const empty = blankWorkflow("workflow", "Parallel workflow");
  const linear = applyCanvasOperations(
    empty,
    addNodeOperations(empty, fieldMappingNodeType, "start"),
  );
  let graph = applyCanvasOperations(
    linear,
    addNodeOperations(linear, joinNodeType, "collect"),
  );
  for (const id of ["left", "right"]) {
    graph = applyCanvasOperations(
      graph,
      addNodeOperations(graph, fieldMappingNodeType, id),
    );
    graph = applyCanvasOperations(
      graph,
      connectionOperations(graph, "start", id),
    );
    graph = applyCanvasOperations(
      graph,
      connectionOperations(graph, id, "collect"),
    );
  }
  graph = applyCanvasOperations(graph, [
    {
      op: "update_node_config",
      node_id: "collect",
      changes: { trigger_rule: "all_terminal" },
    },
    {
      op: "set_outputs",
      outputs: {
        result: { source: "node", node_id: "collect", pointer: "/value" },
      },
    },
  ]);
  expect(graphIssues(graph)).toEqual([]);
  expect(graph.policy).toMatchObject({
    execution_profile: "dag.v1",
    max_parallel_steps: 4,
  });
  expect(graph.edges.filter((edge) => edge.to === "collect")).toHaveLength(2);
  expect(
    applyCanvasOperations(linear, diffGraph(linear, graph).operations),
  ).toEqual(graph);
});

describe("automatic field mapping", () => {
  it("inherits the connected input and updates the result schema without manual mapping", () => {
    const empty = blankWorkflow("workflow", "Mapped workflow");
    const initial = applyCanvasOperations(
      empty,
      addNodeOperations(empty, fieldMappingNodeType, "map"),
    );
    const schema = record({
      reference: { type: "string" },
      count: { type: "integer" },
    });
    const updated = applyCanvasOperations(initial, [
      { op: "set_input_schema", schema },
    ]);
    expect(updated.nodes[0].config.input_schema).toEqual(schema);
    expect(valueSchema(updated.nodes[0])).toEqual(schema);
    const mapped = applyCanvasOperations(updated, [
      {
        op: "update_node_config",
        node_id: "map",
        changes: { fields: [{ source: "reference", target: "id" }] },
      },
    ]);
    expect(valueSchema(mapped.nodes[0])).toEqual(
      record({ id: { type: "string" } }),
    );
  });

  it("inserts a visible mapping for exact compatible fields and never guesses missing names", () => {
    const graph = blankWorkflow("workflow", "Mapped workflow");
    const source = createNode("python.function", "source");
    source.config.output_schema = record({
      id: { type: "string" },
      extra: { type: "integer" },
    });
    const target = createNode("python.function", "target");
    target.config.input_schema = record({ id: { type: "string" } });
    graph.nodes = [source, target];
    graph.entry_node_id = source.id;
    const updated = applyCanvasOperations(
      graph,
      connectionOperations(
        graph,
        "source",
        "target",
        "value",
        "value",
        "automatic",
      ),
    );
    expect(updated.nodes[2].type).toBe(fieldMappingNodeType);
    expect(updated.nodes[2].config.fields).toEqual([
      { source: "id", target: "id" },
    ]);
    expect(updated.edges).toEqual([
      { from: "source", to: "automatic", port: "success" },
      { from: "automatic", to: "target", port: "success" },
    ]);
    expect(
      matchingFields(valueSchema(source), record({ ID: { type: "string" } })),
    ).toEqual([]);
    expect(
      matchingFields(valueSchema(source), record({ id: { type: "integer" } })),
    ).toEqual([]);
  });
});

describe("palette command defaults", () => {
  it("appends mismatched Connection Nodes and inserts a scoped Action to adapt the values", () => {
    const empty = blankWorkflow("workflow", "Connected workflow");
    const initial = applyCanvasOperations(
      empty,
      addNodeOperations(empty, "python.function", "read"),
    );
    const ready = applyGraphOperation(initial, {
      op: "update_node_config",
      node_id: "read",
      changes: { output_schema: { type: "string" } },
    });
    const appended = applyCanvasOperations(
      ready,
      addNodeOperations(ready, "connector.operation", "send"),
    );
    expect(appended.edges).toEqual([
      { from: "read", to: "send", port: "success" },
    ]);
    const updated = applyCanvasOperations(
      appended,
      connectionAdapterOperations(appended, "read", "send", "adapter"),
    );
    expect(updated.edges).toEqual([
      { from: "read", to: "adapter", port: "success" },
      { from: "adapter", to: "send", port: "success" },
    ]);
    expect(
      updated.nodes.find((node) => node.id === "send")?.inputs.value,
    ).toEqual({ source: "node", node_id: "adapter", pointer: "/value" });
    expect(
      updated.nodes.find((node) => node.id === "adapter")?.config,
    ).toMatchObject({
      source: "",
      input_schema: { type: "string" },
      output_schema: appended.nodes[1].config.input_schema,
    });
    expect(
      connectionAdapterOperations(updated, "adapter", "send", "duplicate"),
    ).toEqual([]);
    expect(
      applyCanvasOperations(appended, diffGraph(appended, updated).operations),
    ).toEqual(updated);
  });

  it("keeps a node deleted when React Flow follows it with companion edge removal", () => {
    let value = blankWorkflow("workflow", "Report");
    value = addNodeOperations(value, "python.function", "transform").reduce(
      applyGraphOperation,
      value,
    );
    value = addNodeOperations(value, "python.function", "metrics").reduce(
      applyGraphOperation,
      value,
    );
    value = applyCanvasOperations(value, [
      { op: "remove_node", node_id: "transform" },
    ]);
    value = applyCanvasOperations(value, [
      {
        op: "disconnect_control",
        from_node_id: "transform",
        port: "success",
        to_node_id: "metrics",
      },
    ]);
    expect(value.nodes.map((node) => node.id)).toEqual(["metrics"]);
    expect(value.edges).toEqual([]);
    expect(value.nodes[0].inputs.value).toMatchObject({
      node_id: "transform",
    });
  });
  it("stores dropped coordinates in UI layout without modifying node configuration", () => {
    const before = blankWorkflow("workflow", "Report");
    const after = addNodeOperations(before, "python.function", "transform", {
      x: 125.5,
      y: -40,
    }).reduce(applyGraphOperation, before);
    expect(after.ui).toEqual({
      positions: { transform: { x: 125.5, y: -40 } },
    });
    expect(after.nodes[0].config).not.toHaveProperty("position");
  });
});
