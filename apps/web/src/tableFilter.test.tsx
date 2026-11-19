import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import golden from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import cases from "../../../docs/contracts/table-filter-v1.cases.json";
import readinessCases from "../../../packages/workflow-schema/fixtures/filter-cases.json";
import {
  ApiError,
  filterCounts,
  filterFailureMessage,
  reportEditorReady,
  reportInputReadiness,
} from "./api";
import {
  applyGraphOperation,
  blankWorkflow,
  connectionOperations,
  createNode,
  diffGraph,
  filterConfigValid,
  graphIssues,
  nodePorts,
  orderedNodes,
  workflowHasFilter,
} from "./graph";
import {
  addNodeOperations,
  applyCanvasOperations,
  filterConfigOperations,
  filterInsertionAvailable,
  insertFilterOperations,
  removeNodeOperations,
} from "./graphCommands";
import {
  NodeConfigEditor,
  nodeConfigChanges,
  nodeConfigForm,
} from "./NodeConfigEditor";
import { FilterResults } from "./RunPage";
import { PlanningFilterNotice } from "./PlanningPage";
import { ReportSettings } from "./ReportSettings";

function report(): WorkflowDefinition {
  return structuredClone(golden) as unknown as WorkflowDefinition;
}
function config(column = "region", value = "North") {
  return {
    mode: "all",
    predicates: [{ column, type: "text", operator: "eq", value }],
  };
}
function filtered(): WorkflowDefinition {
  const inserted = applyCanvasOperations(
    report(),
    insertFilterOperations(report(), "filter"),
  );
  return applyCanvasOperations(
    inserted,
    filterConfigOperations(inserted, "filter", config()),
  );
}

describe("closed typed filter configuration", () => {
  it.each(cases.cases)("matches shared contract: $id", (item) => {
    expect(filterConfigValid(item.config)).toBe(item.valid);
  });
  it("rejects coerced modes, unpaired Unicode and NUL before sending JSON", () => {
    expect(filterConfigValid({ ...config(), mode: ["all"] })).toBe(false);
    expect(filterConfigValid(config("region", "\ud800"))).toBe(false);
    expect(filterConfigValid(config("region", "\0"))).toBe(false);
  });
  it("preserves exact column/value whitespace and numeric lexemes through form changes", () => {
    const node = createNode("table.filter", "filter");
    node.config = {
      mode: "any",
      predicates: [
        { column: " region ", type: "text", operator: "eq", value: "  \n" },
        {
          column: "revenue",
          type: "decimal",
          operator: "gte",
          value: "+009007199254740993.10",
        },
      ],
    };
    const before = structuredClone(node.config);
    expect(nodeConfigChanges(node.type, nodeConfigForm(node))).toEqual(before);
    expect(node.config).toEqual(before);
  });
  it("keeps empty text explicit while rejecting blank numeric comparisons", () => {
    const node = createNode("table.filter", "filter");
    node.config = config("region", "");
    expect(nodeConfigChanges(node.type, nodeConfigForm(node))).toEqual(
      node.config,
    );
    node.config = {
      mode: "all",
      predicates: [
        { column: "revenue", type: "decimal", operator: "eq", value: " " },
      ],
    };
    expect(() => nodeConfigChanges(node.type, nodeConfigForm(node))).toThrow(
      "exact decimal conditions",
    );
  });
  it("renders accessible typed controls with archive/save locks and no numeric input coercion", () => {
    const node = createNode("table.filter", "filter");
    node.config = config();
    const html = renderToStaticMarkup(
      <NodeConfigEditor
        node={node}
        disabled
        onApply={vi.fn()}
        onDirty={vi.fn()}
      />,
    );
    expect(html).toContain('<fieldset disabled="">');
    expect(html).toContain('for="filter-mode"');
    expect(html).toContain('for="filter-column-0"');
    expect(html).toContain('for="filter-type-0"');
    expect(html).toContain('for="filter-operator-0"');
    expect(html).toContain('for="filter-value-0"');
    expect(html).toContain("including in rows that would be excluded");
    expect(html).toContain("empty value matches every row");
    expect(html).not.toContain('type="number"');
    expect(html).not.toContain('value="date"');
  });
});

describe("bounded graphical filter authoring", () => {
  it("keeps a saved incomplete filter draft editable after JSON reload", () => {
    const inserted = applyCanvasOperations(
      report(),
      insertFilterOperations(report(), "filter"),
    );
    const reloaded = JSON.parse(JSON.stringify(inserted)) as WorkflowDefinition;
    expect(reportEditorReady(reloaded)).toBe(false);
    const node = reloaded.nodes.find((item) => item.id === "filter")!;
    expect(nodeConfigForm(node).predicates[0].column).toBe("");
    const changed = nodeConfigChanges(node.type, {
      ...nodeConfigForm(node),
      predicates: [
        { column: "region", type: "text", operator: "eq", value: "North" },
      ],
    });
    const repaired = applyCanvasOperations(
      reloaded,
      filterConfigOperations(reloaded, node.id, changed),
    );
    expect(reportEditorReady(repaired)).toBe(true);
    expect(repaired.nodes.find((item) => item.id === "filter")?.id).toBe(
      node.id,
    );
    expect(
      diffGraph(reloaded, repaired).operations.some(
        (operation) => operation.op === "remove_node",
      ),
    ).toBe(false);
  });
  it("requires a connected entry reader before inserting a single filter", () => {
    expect(filterInsertionAvailable(blankWorkflow("blank", "Blank"))).toBe(
      false,
    );
    expect(() =>
      addNodeOperations(
        blankWorkflow("blank", "Blank"),
        "table.filter",
        "filter",
      ),
    ).toThrow("Connect the first CSV or XLSX reader");
    expect(filterInsertionAvailable(report())).toBe(true);
    expect(filterInsertionAvailable(filtered())).toBe(false);
    expect(() => insertFilterOperations(filtered(), "second_filter")).toThrow(
      "one filter",
    );
  });
  it("inserts a configured table step with an explicit settings checkpoint and preserves old IDs/layout", () => {
    const source = report();
    const positions = {
      parse: { x: 10, y: 20 },
      aggregate: { x: 400, y: 20 },
      pdf: { x: 700, y: 20 },
      download: { x: 1000, y: 20 },
    };
    source.ui = { zoom: 0.8, positions };
    const original = structuredClone(source);
    const inserted = applyCanvasOperations(
      source,
      insertFilterOperations(source, "filter", { x: 220, y: 180 }),
    );
    expect(source).toEqual(original);
    expect(
      inserted.nodes
        .filter((node) => node.id !== "filter")
        .map((node) => node.id),
    ).toEqual(source.nodes.map((node) => node.id));
    for (const node of source.nodes)
      expect(inserted.ui?.positions).toHaveProperty(
        node.id,
        positions[node.id as keyof typeof positions],
      );
    expect(inserted.ui).toMatchObject({ zoom: 0.8 });
    expect(inserted.ui?.positions).toHaveProperty("filter", { x: 220, y: 180 });
    expect(orderedNodes(inserted).map((node) => node.id)).toEqual([
      "parse",
      "filter",
      "aggregate",
      "pdf",
      "download",
    ]);
    expect(
      inserted.nodes.find((node) => node.id === "aggregate")?.inputs
        .table_artifact,
    ).toEqual({
      source: "node",
      node_id: "filter",
      pointer: "/table_artifact",
    });
    expect(reportEditorReady(inserted)).toBe(false);
    expect(
      graphIssues(inserted).some(
        (issue) => issue.code === "FILTER_CONFIG_INVALID",
      ),
    ).toBe(true);
    const prepared = applyCanvasOperations(
      inserted,
      filterConfigOperations(inserted, "filter", config()),
    );
    expect(reportEditorReady(prepared)).toBe(true);
    const patch = diffGraph(source, prepared);
    expect(
      patch.operations.filter((operation) => operation.op === "remove_node"),
    ).toEqual([]);
    expect(applyCanvasOperations(source, patch.operations)).toEqual(prepared);
  });
  it("removes a recognized filter and reconnects control/data atomically without deleting other nodes", () => {
    const before = filtered();
    const original = structuredClone(before);
    const after = applyCanvasOperations(
      before,
      removeNodeOperations(before, "filter"),
    );
    expect(before).toEqual(original);
    expect(orderedNodes(after).map((node) => node.id)).toEqual([
      "parse",
      "aggregate",
      "pdf",
      "download",
    ]);
    expect(
      after.nodes.find((node) => node.id === "aggregate")?.inputs
        .table_artifact,
    ).toEqual({ source: "node", node_id: "parse", pointer: "/table_artifact" });
    expect(after.outputs).toEqual(before.outputs);
    expect(reportEditorReady(after)).toBe(true);
    expect(after.ui?.positions).not.toHaveProperty("filter");
  });
  it("does not invent repairs for an already malformed filter placement", () => {
    const source = filtered();
    source.edges = source.edges.filter((edge) => edge.to !== "filter");
    const operations = removeNodeOperations(source, "filter");
    expect(operations).toEqual([{ op: "remove_node", node_id: "filter" }]);
    expect(
      graphIssues(applyCanvasOperations(source, operations)).some(
        (issue) => issue.code === "DANGLING_BINDING",
      ),
    ).toBe(true);
  });
  it("keeps malformed branch/cycle deletion available without inventing a reconnect", () => {
    const source = filtered();
    source.edges.push({ from: "parse", port: "success", to: "pdf" });
    expect(removeNodeOperations(source, "filter")).toEqual([
      { op: "remove_node", node_id: "filter" },
    ]);
    const cyclic = report();
    cyclic.edges.push({ from: "download", port: "success", to: "parse" });
    expect(filterInsertionAvailable(cyclic)).toBe(false);
  });
  it("exposes only the table output and rejects scalar-count connection handles", () => {
    const node = createNode("table.filter", "filter");
    expect(nodePorts(node)).toEqual({
      inputs: [{ id: "table_artifact", name: "table_artifact", kind: "table" }],
      outputs: [
        { id: "table_artifact", name: "table_artifact", kind: "table" },
      ],
    });
    let value = applyGraphOperation(blankWorkflow("ports", "Ports"), {
      op: "add_node",
      node,
    });
    value = applyGraphOperation(value, {
      op: "add_node",
      node: createNode("table.aggregate", "aggregate"),
    });
    expect(() =>
      connectionOperations(
        value,
        "filter",
        "aggregate",
        "matched_row_count",
        "table_artifact",
      ),
    ).toThrow("matching output and input");
    expect(() => connectionOperations(value, "aggregate", "filter")).toThrow(
      "matching table, metrics",
    );
  });
  it("declares raw filter/first-calculation columns in the reader and enforces the 100-column cap", () => {
    let source = filtered();
    source.nodes.find((node) => node.id === "aggregate")!.config.group_by = [
      "department",
    ];
    source = applyCanvasOperations(
      source,
      filterConfigOperations(source, "filter", config("country")),
    );
    expect(
      source.nodes.find((node) => node.id === "parse")!.config.required_columns,
    ).toEqual(["region", "product", "revenue", "country", "department"]);
    const reader = source.nodes.find((node) => node.id === "parse")!;
    reader.config.required_columns = Array.from(
      { length: 100 },
      (_, index) => `column_${index}`,
    );
    const before = structuredClone(source);
    expect(() =>
      filterConfigOperations(source, "filter", config("additional")),
    ).toThrow("at most 100 required source columns");
    expect(source).toEqual(before);
  });
});

describe("filtered report readiness", () => {
  it.each(readinessCases)("matches backend readiness: $name", (item) => {
    expect(
      reportEditorReady(item.document as unknown as WorkflowDefinition),
    ).toBe(item.editor_ready);
  });
  it("requires exact declared filter headers in the full selected source preview", () => {
    let source = filtered();
    source = applyCanvasOperations(
      source,
      filterConfigOperations(source, "filter", config("country")),
    );
    const preview = {
      columns: ["region", "product", "revenue"],
      rows: [],
      row_count: 4,
      truncated: false,
    };
    expect(reportInputReadiness(preview, source)).toMatchObject({
      ready: false,
      missingColumns: ["country"],
    });
    expect(
      reportInputReadiness(
        { ...preview, columns: [...preview.columns, "country"] },
        source,
      ).ready,
    ).toBe(true);
  });
  it("does not require derived second-aggregate names in the raw upload", () => {
    const source = structuredClone(
      readinessCases.find(
        (item) =>
          item.name === "derived aggregate chain keeps raw reader columns",
      )!.document,
    ) as unknown as WorkflowDefinition;
    expect(
      reportInputReadiness(
        {
          columns: ["region", "product", "revenue"],
          rows: [],
          row_count: 2,
          truncated: false,
        },
        source,
      ).ready,
    ).toBe(true);
  });
});

describe("safe filter run details", () => {
  it("only accepts bounded integer counters with a consistent sum", () => {
    expect(
      filterCounts({
        input_row_count: 3,
        matched_row_count: 2,
        excluded_row_count: 1,
        private_rows: ["private"],
      }),
    ).toEqual({ input: 3, matched: 2, excluded: 1 });
    for (const value of [
      null,
      {},
      { input_row_count: 3, matched_row_count: 3, excluded_row_count: 1 },
      {
        input_row_count: 10001,
        matched_row_count: 10001,
        excluded_row_count: 0,
      },
      { input_row_count: true, matched_row_count: 1, excluded_row_count: 0 },
      { input_row_count: "3", matched_row_count: 2, excluded_row_count: 1 },
    ])
      expect(filterCounts(value)).toBeNull();
    expect(
      filterCounts(
        Object.create({
          input_row_count: 3,
          matched_row_count: 2,
          excluded_row_count: 1,
        }),
      ),
    ).toBeNull();
  });
  it("distinguishes no matches, an empty source and unfiltered empty input without revealing values", () => {
    expect(
      filterFailureMessage("TABLE_EMPTY", {
        input: 4,
        matched: 0,
        excluded: 4,
      }),
    ).toContain("No rows matched the filter");
    expect(
      filterFailureMessage("TABLE_EMPTY", {
        input: 0,
        matched: 0,
        excluded: 0,
      }),
    ).toContain("source has no data rows");
    expect(filterFailureMessage("TABLE_EMPTY", null)).toContain(
      "table entering the calculation",
    );
    const html = renderToStaticMarkup(
      <FilterResults
        counts={{ input: 4, matched: 0, excluded: 4 }}
        pending={false}
        error={null}
        onRetry={vi.fn()}
      />,
    );
    expect(html).toContain("Rows kept");
    expect(html).toContain("No rows matched");
    expect(html).toContain("no zero-valued report was invented");
    expect(html).not.toContain("PRIVATE_FILTER");
  });
  it("renders loading, unavailable and safe privacy explanations", () => {
    expect(
      renderToStaticMarkup(
        <FilterResults counts={null} pending error={null} onRetry={vi.fn()} />,
      ),
    ).toContain("Loading filter counts");
    expect(
      renderToStaticMarkup(
        <FilterResults
          counts={null}
          pending={false}
          error={null}
          onRetry={vi.fn()}
        />,
      ),
    ).toContain("Filter counts are unavailable");
    expect(
      new ApiError(409, "PLANNING_FILTER_CONTEXT_UNSUPPORTED").message,
    ).toContain("Edit the filter in the graphical builder");
    expect(new ApiError(422, "EXPORT_FILTER_UNSUPPORTED").message).toContain(
      "Export and settings duplication are unavailable",
    );
    expect(
      new ApiError(422, "PLANNING_FILTER_LITERAL_UNCONFIRMED").message,
    ).toContain("exact filter comparison values");
  });
});

describe("filtered scope and privacy guidance", () => {
  it("detects saved filter nodes without classifying filter-like literal data as a node", () => {
    expect(workflowHasFilter(filtered())).toBe(true);
    expect(workflowHasFilter(report())).toBe(false);
    expect(
      workflowHasFilter({
        nodes: [{ type: "table.aggregate", config: { type: "table.filter" } }],
      }),
    ).toBe(false);
    for (const value of [null, {}, [], { nodes: null }, { nodes: [null] }])
      expect(workflowHasFilter(value)).toBe(false);
  });
  it("explains blocked saved-filter planning and offers the keyboard-accessible graph route", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <PlanningFilterNotice workflowId="saved" />
      </MemoryRouter>,
    );
    expect(html).toContain('role="status"');
    expect(html).toContain("Saved filter values stay outside model context");
    expect(html).toContain('href="/app/workflows/saved/build"');
    expect(html).toContain("Edit graph");
    expect(html).not.toContain('type="checkbox"');
    expect(html).not.toContain("PRIVATE_FILTER");
  });
  it("describes totals from input rows without claiming filtered reports cover the source file", () => {
    const node = createNode("table.aggregate", "aggregate");
    node.config.group_by = [];
    const configHtml = renderToStaticMarkup(
      <NodeConfigEditor
        node={node}
        disabled={false}
        onApply={vi.fn()}
        onDirty={vi.fn()}
      />,
    );
    const reportHtml = renderToStaticMarkup(
      <ReportSettings
        value={{
          name: "Filtered totals",
          groups: [],
          groupingMode: "whole_file",
          aggregateVersion: "1.1.0",
          maxRows: 10000,
        }}
        disabled={false}
        onChange={vi.fn()}
      />,
    );
    for (const html of [configHtml, reportHtml]) {
      expect(html).toContain("All input rows (one totals row)");
      expect(html).toContain("A preceding filter determines which rows arrive");
      expect(html).not.toContain("from all source rows");
    }
    expect(reportHtml).toContain("reader validates the full file");
  });
});
