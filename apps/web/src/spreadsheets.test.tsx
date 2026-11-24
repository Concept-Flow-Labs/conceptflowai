import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  failureMessage,
  uploadTabular,
  validateFile,
  type Preview,
} from "./api";
import { WorkbookSelector } from "./WorkbookSelector";
import {
  defaultWorkbookSheet,
  isWorkbook,
  tabularMediaType,
  validSheetSelection,
  XLSX_MEDIA_TYPE,
  type WorkbookInspection,
} from "./spreadsheets";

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
});
