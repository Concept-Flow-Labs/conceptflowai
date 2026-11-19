import type { Preview } from "./api";
export const XLSX_MEDIA_TYPE =
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
export const TABULAR_ACCEPT = `.csv,text/csv,.xlsx,${XLSX_MEDIA_TYPE}`;
export interface SheetSelection {
  sheetName: string;
  headerRow: number;
}
export interface WorkbookSheet {
  name: string;
  visible?: boolean;
  physical_row_count: number;
  column_count: number;
  sample_rows: { row_number: number; cells: unknown[] }[];
  truncated: boolean;
  eligible: boolean;
  error_code?: string | null;
  merged_ranges?: unknown[];
}
export interface WorkbookInspection {
  format: "xlsx";
  sheets: WorkbookSheet[];
  default_sheet: string | null;
}
export function isWorkbook(
  value: Preview | WorkbookInspection | undefined,
): value is WorkbookInspection {
  return (
    !!value &&
    "format" in value &&
    value.format === "xlsx" &&
    "sheets" in value &&
    Array.isArray(value.sheets)
  );
}
export function tabularMediaType(name: string): string | null {
  const lower = name.toLowerCase();
  return lower.endsWith(".csv")
    ? "text/csv"
    : lower.endsWith(".xlsx")
      ? XLSX_MEDIA_TYPE
      : null;
}
export function validSheetSelection(selection: SheetSelection): boolean {
  return (
    selection.sheetName.length > 0 &&
    Array.from(selection.sheetName).length <= 31 &&
    Number.isInteger(selection.headerRow) &&
    selection.headerRow >= 1 &&
    selection.headerRow <= 20
  );
}
export function defaultWorkbookSheet(
  inspection: WorkbookInspection,
): string | null {
  const eligible = inspection.sheets.filter(
    (sheet) => sheet.eligible && sheet.visible !== false,
  );
  return eligible.length === 1 && eligible[0].name === inspection.default_sheet
    ? inspection.default_sheet
    : null;
}
