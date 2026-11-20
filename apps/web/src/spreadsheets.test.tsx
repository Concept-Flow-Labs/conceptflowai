import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import fixture from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import {
  draftPatch,
  failureMessage,
  reportInputReadiness,
  uploadTabular,
  validateFile,
  type Preview,
} from "./api";
import {
  applyGraphOperation,
  connectionOperations,
  createNode,
  orderedNodes,
} from "./graph";
import {
  nodeConfigChanges,
  nodeConfigForm,
  NodeConfigEditor,
} from "./NodeConfigEditor";
import { planningArtifactContext, planningContextKey } from "./planning";
import { PlanningConsent } from "./PlanningViews";
import { WorkbookSelector } from "./WorkbookSelector";
import {
  defaultWorkbookSheet,
  isWorkbook,
  tabularMediaType,
  validSheetSelection,
  XLSX_MEDIA_TYPE,
  type WorkbookInspection,
} from "./spreadsheets";

const golden =
  fixture as unknown as import("@conceptflowai/workflow-schema").WorkflowDefinition;
const inspection: WorkbookInspection = {
  format: "xlsx",
  default_sheet: null,
  sheets: [
    {
      name: "Sales Q1",
      physical_row_count: 5,
      column_count: 3,
      sample_rows: [
        { row_number: 1, cells: ["Sales report", null, null] },
        { row_number: 2, cells: ["region", "product", "revenue"] },
        { row_number: 3, cells: ["East", "A", "12.30"] },
      ],
      truncated: false,
      eligible: true,
    },
    {
      name: "Archive",
      physical_row_count: 2,
      column_count: 3,
      sample_rows: [],
      truncated: false,
      eligible: true,
    },
  ],
};
const selection = { sheetName: "Sales Q1", headerRow: 2 };
const preview: Preview = {
  columns: ["region", "product", "revenue"],
  rows: [["East", "A", "12.30"]],
  row_count: 3,
  truncated: false,
  source_format: "xlsx",
  sheet_name: selection.sheetName,
  header_row: 2,
};
function xlsxDefinition() {
  const value = structuredClone(golden);
  value.nodes[0] = {
    ...value.nodes[0],
    type: "file.read_xlsx",
    config: {
      ...value.nodes[0].config,
      sheet_name: selection.sheetName,
      header_row: 2,
    },
  };
  return value;
}
afterEach(() => vi.unstubAllGlobals());

describe("tabular input formats", () => {
  it("explains current and historical missing-sheet errors with actionable selection guidance", () => {
    expect(failureMessage("XLSX_SHEET_NOT_FOUND")).toContain(
      "Choose an available worksheet",
    );
    expect(failureMessage("XLSX_SHEET_UNAVAILABLE")).toBe(
      failureMessage("XLSX_SHEET_NOT_FOUND"),
    );
  });
  it("maps only CSV/XLSX extensions to the reserved upload MIME regardless of browser MIME guesses", () => {
    expect(tabularMediaType("sales.CSV")).toBe("text/csv");
    expect(tabularMediaType("sales.XLSX")).toBe(XLSX_MEDIA_TYPE);
    for (const name of [
      "sales.xls",
      "sales.xlsm",
      "sales.xlsx.exe",
      "sales.zip",
      "sales",
    ]) {
      expect(tabularMediaType(name)).toBeNull();
      expect(validateFile({ name, size: 10 }, 100)).toContain("CSV or XLSX");
    }
    expect(validateFile({ name: "sales.xlsx", size: 10 }, 100)).toBeNull();
    expect(validateFile({ name: "sales.xlsx", size: 0 }, 100)).toContain(
      "empty",
    );
    expect(validateFile({ name: "sales.xlsx", size: 101 }, 100)).toContain(
      "smaller",
    );
  });
  it("reserves XLSX with its exact media type and preserves completed upload idempotency", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          artifact: { id: "xlsx", state: "READY" },
          upload_url: null,
          upload_headers: {},
        }),
        { headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetcher);
    const file = new File(["synthetic bytes"], "sales.xlsx", {
      type: "application/octet-stream",
    });
    await uploadTabular(file, "workspace", "csrf", "digest", "same-key");
    const body = JSON.parse(fetcher.mock.calls[0][1].body);
    expect(body).toEqual({
      workspace_id: "workspace",
      file_name: "sales.xlsx",
      media_type: XLSX_MEDIA_TYPE,
      size_bytes: file.size,
      sha256: "digest",
    });
    expect(fetcher.mock.calls[0][1].headers.get("Idempotency-Key")).toBe(
      "same-key",
    );
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("never guesses an active or first sheet in multi-sheet workbooks", () => {
    expect(isWorkbook(inspection)).toBe(true);
    expect(isWorkbook(preview)).toBe(false);
    expect(
      defaultWorkbookSheet({ ...inspection, default_sheet: "Sales Q1" }),
    ).toBeNull();
    expect(
      defaultWorkbookSheet({
        ...inspection,
        sheets: [inspection.sheets[0]],
        default_sheet: "Sales Q1",
      }),
    ).toBe("Sales Q1");
    expect(
      defaultWorkbookSheet({
        ...inspection,
        sheets: [inspection.sheets[0]],
        default_sheet: null,
      }),
    ).toBeNull();
    expect(
      defaultWorkbookSheet({
        ...inspection,
        default_sheet: "Sales Q1",
        sheets: [
          inspection.sheets[0],
          { ...inspection.sheets[1], visible: false },
        ],
      }),
    ).toBe("Sales Q1");
    expect(
      defaultWorkbookSheet({
        ...inspection,
        sheets: [{ ...inspection.sheets[0], eligible: false }],
        default_sheet: "Sales Q1",
      }),
    ).toBeNull();
  });
  it.each([0, 21, 1.5, Number.NaN, Number.POSITIVE_INFINITY])(
    "rejects invalid physical header row %s",
    (headerRow) =>
      expect(validSheetSelection({ ...selection, headerRow })).toBe(false),
  );
  it("requires a named worksheet while supporting exact names and the boundary header rows", () => {
    expect(validSheetSelection({ ...selection, headerRow: 1 })).toBe(true);
    expect(validSheetSelection({ ...selection, headerRow: 20 })).toBe(true);
    expect(validSheetSelection({ ...selection, sheetName: "" })).toBe(false);
    expect(
      validSheetSelection({ ...selection, sheetName: "x".repeat(32) }),
    ).toBe(false);
    expect(
      validSheetSelection({ ...selection, sheetName: "😀".repeat(31) }),
    ).toBe(true);
  });
});

describe("explicit saved XLSX report sources", () => {
  it("switches only the source through canonical operations while preserving downstream settings, references and layout", () => {
    const original = structuredClone(golden);
    original.ui = { positions: { parse: { x: 10, y: 20 } } };
    const patch = draftPatch(original.name, ["region"], 10000, original, {
      sourceFormat: "xlsx",
      ...selection,
    });
    const result = patch.operations.reduce(applyGraphOperation, original);
    expect(orderedNodes(result).map((node) => node.id)).toEqual(
      original.nodes.map((node) => node.id),
    );
    expect(orderedNodes(result)[0]).toMatchObject({
      id: "parse",
      type: "file.read_xlsx",
      config: {
        sheet_name: "Sales Q1",
        header_row: 2,
        max_rows: 10000,
        required_columns: ["region", "product", "revenue"],
      },
    });
    expect(result.nodes.filter((node) => node.id !== "parse")).toEqual(
      original.nodes.filter((node) => node.id !== "parse"),
    );
    expect(result.edges).toHaveLength(original.edges.length);
    expect(result.edges).toEqual(expect.arrayContaining(original.edges));
    expect(result.outputs).toEqual(original.outputs);
    expect(result.input_schema).toEqual(original.input_schema);
    expect(result.ui).toEqual(original.ui);
    expect(result.policy).toEqual(original.policy);
    const back = draftPatch(result.name, ["region"], 10000, result, {
      sourceFormat: "csv",
      sheetName: "",
      headerRow: 1,
    }).operations.reduce(applyGraphOperation, result);
    expect(orderedNodes(back)[0].type).toBe("file.read_csv");
    expect(orderedNodes(back)[0].config).not.toHaveProperty("sheet_name");
    expect(back.edges).toHaveLength(original.edges.length);
    expect(back.edges).toEqual(expect.arrayContaining(original.edges));
  });
  it("keeps all old CSV patch fields unchanged when no source change is requested", () => {
    expect(
      draftPatch(golden.name, ["region"], 10000, golden).operations,
    ).toEqual([
      { op: "set_metadata", name: golden.name },
      {
        op: "update_node_config",
        node_id: "parse",
        changes: { max_rows: 10000 },
      },
      {
        op: "update_node_config",
        node_id: "aggregate",
        changes: { group_by: ["region"] },
      },
    ]);
  });
  it("cannot save a missing sheet or invalid header and cannot run a mismatched source selection", () => {
    expect(() =>
      draftPatch(golden.name, ["region"], 10000, golden, {
        sourceFormat: "xlsx",
        sheetName: "",
        headerRow: 1,
      }),
    ).toThrow("worksheet");
    expect(reportInputReadiness(preview, xlsxDefinition()).ready).toBe(true);
    for (const change of [
      { source_format: "csv" as const },
      { sheet_name: "Archive" },
      { header_row: 1 },
    ])
      expect(
        reportInputReadiness({ ...preview, ...change }, xlsxDefinition()).ready,
      ).toBe(false);
    expect(reportInputReadiness(preview, golden).ready).toBe(false);
    expect(
      reportInputReadiness(
        {
          ...preview,
          source_format: undefined,
          sheet_name: undefined,
          header_row: undefined,
        },
        golden,
      ).ready,
    ).toBe(true);
  });
  it("adds an explicit XLSX source with the same typed table port and no guessed worksheet", () => {
    const node = createNode("file.read_xlsx", "xlsx");
    expect(node.config.sheet_name).toBe("");
    expect(node.config.header_row).toBe(1);
    expect(node.inputs).toEqual({
      artifact_id: { source: "input", pointer: "/source_file" },
    });
    const graph = xlsxDefinition();
    expect(
      connectionOperations({ ...graph, edges: [] }, "parse", "aggregate"),
    ).toContainEqual({
      op: "set_binding",
      node_id: "aggregate",
      input_name: "table_artifact",
      binding: { source: "node", node_id: "parse", pointer: "/table_artifact" },
    });
    const form = {
      ...nodeConfigForm(node),
      sheetName: " Exact sheet ",
      headerRow: "20",
    };
    expect(nodeConfigChanges(node.type, form)).toMatchObject({
      sheet_name: " Exact sheet ",
      header_row: 20,
    });
    expect(() =>
      nodeConfigChanges(node.type, { ...form, headerRow: "21" }),
    ).toThrow("whole number");
    const html = renderToStaticMarkup(
      <NodeConfigEditor
        node={node}
        disabled={false}
        onApply={() => {}}
        onDirty={() => {}}
      />,
    );
    expect(html).toContain('for="node-sheet"');
    expect(html).toContain('for="node-header"');
  });
});

describe("workbook review and planner disclosure", () => {
  it("renders physical row numbers, a deliberate worksheet choice and escaped sample data", () => {
    const value = {
      ...inspection,
      sheets: [
        {
          ...inspection.sheets[0],
          sample_rows: [{ row_number: 2, cells: ["<script>name</script>"] }],
        },
      ],
    };
    const html = renderToStaticMarkup(
      <WorkbookSelector
        inspection={value}
        value={selection}
        disabled={false}
        onChange={() => {}}
      />,
    );
    expect(html).toContain("2 · header");
    expect(html).toContain("&lt;script&gt;name&lt;/script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain('min="1" max="20"');
    const empty = renderToStaticMarkup(
      <WorkbookSelector
        inspection={inspection}
        value={{ sheetName: "", headerRow: 1 }}
        disabled={false}
        onChange={() => {}}
      />,
    );
    expect(empty).toContain(
      '<option value="" selected="">Choose a worksheet</option>',
    );
  });
  it("keeps CSV request bytes compatible and excludes preview rows from XLSX planning payloads", () => {
    expect(JSON.stringify(planningArtifactContext("artifact"))).toBe(
      '{"artifact_id":"artifact"}',
    );
    expect(
      planningArtifactContext("artifact", {
        ...selection,
        sample_rows: [["PRIVATE_ROW"]],
      } as typeof selection),
    ).toEqual({
      artifact_id: "artifact",
      sheet_name: "Sales Q1",
      header_row: 2,
    });
    expect(
      JSON.stringify(planningArtifactContext("artifact", selection)),
    ).not.toContain("PRIVATE_ROW");
  });
  it("renews consent for changed sheet/header metadata and accurately discloses them", () => {
    const context = {
      provider: "remote",
      model: "pinned",
      prompt: "Report",
      workflowId: "workflow",
      draftEditToken: "token",
      artifactId: "artifact",
      columns: ["region"],
      ...selection,
    };
    const key = planningContextKey(context);
    expect(planningContextKey({ ...context, sheetName: "Other" })).not.toBe(
      key,
    );
    expect(planningContextKey({ ...context, headerRow: 3 })).not.toBe(key);
    const html = renderToStaticMarkup(
      <PlanningConsent
        provider={{
          id: "remote",
          label: "Remote",
          models: [],
          external_processing: true,
          streaming: false,
          structured_output: true,
        }}
        model="pinned"
        checked={false}
        disabled={false}
        onChange={() => {}}
        columns={["region"]}
        workbookSelection={selection}
      />,
    );
    expect(html).toContain("Sales Q1");
    expect(html).toContain("physical header row");
    expect(html).toContain("XLSX data rows");
    expect(html).toContain("filenames");
    expect(html).not.toContain('checked=""');
  });
});
