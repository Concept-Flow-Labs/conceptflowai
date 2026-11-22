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
  diffGraph,
} from "./graph";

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
    value = addNodeOperations(value, "file.read_csv", "csv").reduce(
      applyGraphOperation,
      value,
    );
    value = addNodeOperations(value, "table.aggregate", "metrics").reduce(
      applyGraphOperation,
      value,
    );
    value = connectionOperations(value, "csv", "metrics").reduce(
      applyGraphOperation,
      value,
    );
    value = applyCanvasOperations(value, [
      { op: "remove_node", node_id: "csv" },
    ]);
    value = applyCanvasOperations(value, [
      {
        op: "disconnect_control",
        from_node_id: "csv",
        port: "success",
        to_node_id: "metrics",
      },
    ]);
    expect(value.nodes.map((node) => node.id)).toEqual(["metrics"]);
    expect(value.edges).toEqual([]);
    expect(value.nodes[0].inputs.table_artifact).toMatchObject({
      node_id: "csv",
    });
  });
  it.each(["file.read_csv", "file.read_xlsx"] as const)(
    "declares the source input when adding %s to a blank draft",
    (type) => {
      const before = blankWorkflow("legacy", "Legacy draft");
      before.input_schema = {
        type: "object",
        properties: {},
        additionalProperties: false,
      };
      const operations = addNodeOperations(before, type, "csv");
      const after = operations.reduce(applyGraphOperation, before);
      expect(after.input_schema.required).toEqual(["source_file"]);
      expect(after.input_schema.properties).toMatchObject({
        source_file: { type: "string" },
      });
      expect(after.nodes[0].inputs.artifact_id).toEqual({
        source: "input",
        pointer: "/source_file",
      });
      expect(after.entry_node_id).toBe("csv");
      expect(before.nodes).toEqual([]);
    },
  );
  it.each([{ type: "string" }, { type: "integer" }])(
    "repairs optional or incompatible preexisting input %j",
    (schema) => {
      const before = blankWorkflow("legacy", "Legacy draft");
      before.input_schema = {
        type: "object",
        properties: { sales_file: schema },
        required: [],
        additionalProperties: false,
      };
      const after = addNodeOperations(before, "file.read_csv", "csv").reduce(
        applyGraphOperation,
        before,
      );
      expect(after.input_schema.required).toEqual(["sales_file"]);
      expect(after.input_schema.properties).toMatchObject({
        sales_file: { type: "string" },
      });
    },
  );
  it("keeps first-step identity and existing outputs when adding more steps", () => {
    const base = blankWorkflow("workflow", "Report");
    const source = addNodeOperations(base, "file.read_csv", "csv").reduce(
      applyGraphOperation,
      base,
    );
    const output = addNodeOperations(
      source,
      "artifact.output",
      "result",
    ).reduce(applyGraphOperation, source);
    const second = addNodeOperations(
      output,
      "artifact.output",
      "other_result",
    ).reduce(applyGraphOperation, output);
    expect(second.entry_node_id).toBe("csv");
    expect(second.outputs.report).toEqual({
      source: "node",
      node_id: "result",
      pointer: "/artifact_id",
    });
  });
  it("stores dropped coordinates in UI layout without modifying node configuration", () => {
    const before = blankWorkflow("workflow", "Report");
    const after = addNodeOperations(before, "file.read_csv", "csv", {
      x: 125.5,
      y: -40,
    }).reduce(applyGraphOperation, before);
    expect(after.ui).toEqual({ positions: { csv: { x: 125.5, y: -40 } } });
    expect(after.nodes[0].config).not.toHaveProperty("position");
  });
});
