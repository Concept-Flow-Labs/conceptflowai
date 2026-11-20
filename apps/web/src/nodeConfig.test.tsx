import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { createNode } from "./graph";
import {
  NodeConfigEditor,
  nodeConfigChanges,
  nodeConfigForm,
} from "./NodeConfigEditor";

describe("graph configuration form", () => {
  it("requires the expanded contract for whole-file totals and Count nonempty", () => {
    const node = createNode("table.aggregate", "metrics");
    const form = {
      ...nodeConfigForm(node),
      groupingMode: "whole_file" as const,
      metrics: [
        {
          column: "revenue",
          operation: "count_nonempty" as const,
          output: "records",
        },
      ],
    };
    expect(nodeConfigChanges(node.type, form, "1.1.0")).toMatchObject({
      group_by: [],
      metrics: [
        { column: "revenue", operation: "count_nonempty", output: "records" },
      ],
    });
    expect(() => nodeConfigChanges(node.type, form, "1.0.0")).toThrow(
      "Enable whole-file totals",
    );
    expect(node.config.group_by).toEqual([]);
  });
  it("rejects a cleared grouped-mode input instead of silently treating it as whole-file totals", () => {
    const node = createNode("table.aggregate", "metrics");
    expect(() =>
      nodeConfigChanges(
        node.type,
        {
          ...nodeConfigForm(node),
          groupBy: " , ",
          groupingMode: "groups",
        },
        "1.1.0",
      ),
    ).toThrow("Choose a grouping column");
  });
  it("keeps expanded choices unavailable until the user explicitly upgrades a legacy draft", () => {
    const legacy = {
      ...createNode("table.aggregate", "metrics"),
      type_version: "1.0.0",
    };
    const html = renderToStaticMarkup(
      <NodeConfigEditor
        node={legacy}
        disabled={false}
        onApply={vi.fn()}
        onDirty={vi.fn()}
        onUpgrade={vi.fn()}
      />,
    );
    expect(html).toContain('value="whole_file" disabled=""');
    expect(html).not.toContain('value="count_nonempty"');
    expect(html).toContain("Enable expanded calculations");
    expect(html).toContain("Existing calculations keep their current policies");
  });
  it("explains exact whole-file and nonempty semantics with an explicitly selected calculation", () => {
    const node = createNode("table.aggregate", "metrics");
    node.config.group_by = [];
    node.config.metrics = [
      { column: "revenue", operation: "count_nonempty", output: "records" },
    ];
    const html = renderToStaticMarkup(
      <NodeConfigEditor
        node={node}
        disabled={false}
        onApply={vi.fn()}
        onDirty={vi.fn()}
      />,
    );
    expect(html).toContain('value="whole_file" selected=""');
    expect(html).toContain('value="count_nonempty" selected=""');
    expect(html).toContain(
      "skips empty or whitespace-only cells and counts zero",
    );
    expect(html).toContain("Count rejects empty metric cells");
    expect(html).toContain("mixed currencies are rejected");
    expect(html).not.toContain('for="node-grouping"');
  });
  it("supports arbitrary column names from a previous aggregation", () => {
    const node = createNode("table.aggregate", "second");
    const form = {
      ...nodeConfigForm(node),
      groupingMode: "groups" as const,
      groupBy: "department, currency",
      metrics: [
        {
          column: "subtotal",
          operation: "sum" as const,
          output: "grand_total",
        },
      ],
    };
    expect(nodeConfigChanges(node.type, form)).toMatchObject({
      group_by: ["department", "currency"],
      metrics: [
        { column: "subtotal", operation: "sum", output: "grand_total" },
      ],
    });
    expect(node.config.group_by).toEqual([]);
  });
  it.each(["", "1.5", "1e3", "Infinity", "10001"])(
    "rejects invalid CSV row limit %s before JSON serialization",
    (value) => {
      const node = createNode("file.read_csv", "csv");
      expect(() =>
        nodeConfigChanges(node.type, {
          ...nodeConfigForm(node),
          maxRows: value,
        }),
      ).toThrow("whole number");
    },
  );
  it("locks native controls during save and explains the fixed PDF column bound", () => {
    const node = createNode("table.aggregate", "metrics");
    node.config.group_by = ["department"];
    const html = renderToStaticMarkup(
      <NodeConfigEditor
        node={node}
        disabled
        onApply={vi.fn()}
        onDirty={vi.fn()}
      />,
    );
    expect(html).toContain('<fieldset disabled="">');
    expect(html).toContain("12 total columns");
    expect(html).toContain('for="node-grouping"');
  });
});
