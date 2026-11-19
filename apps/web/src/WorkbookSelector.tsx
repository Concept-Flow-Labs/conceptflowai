import { useEffect } from "react";
import {
  defaultWorkbookSheet,
  type SheetSelection,
  type WorkbookInspection,
} from "./spreadsheets";
import { failureMessage } from "./api";
export function WorkbookSelector({
  inspection,
  value,
  disabled,
  onChange,
}: {
  inspection: WorkbookInspection;
  value: SheetSelection;
  disabled: boolean;
  onChange: (value: SheetSelection) => void;
}) {
  const defaultSheet = defaultWorkbookSheet(inspection);
  useEffect(() => {
    if (!value.sheetName && defaultSheet)
      onChange({ ...value, sheetName: defaultSheet });
  }, [defaultSheet, value, onChange]);
  const sheet = inspection.sheets.find((item) => item.name === value.sheetName);
  return (
    <section
      className="planning-form"
      aria-label="Select workbook worksheet and header"
    >
      <div className="settings-row">
        <div>
          <label htmlFor="workbook-sheet">Worksheet</label>
          <select
            id="workbook-sheet"
            value={sheet?.eligible ? value.sheetName : ""}
            disabled={disabled}
            onChange={(event) =>
              onChange({ ...value, sheetName: event.target.value })
            }
            required
          >
            <option value="">Choose a worksheet</option>
            {inspection.sheets.map((item) => (
              <option
                key={item.name}
                value={item.name}
                disabled={!item.eligible}
              >
                {item.name}
                {item.visible === false ? " · hidden" : ""}
                {!item.eligible ? " · unavailable" : ""}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="workbook-header">
            Header row (physical row 1–20)
          </label>
          <input
            id="workbook-header"
            type="number"
            min={1}
            max={20}
            required
            value={value.headerRow || ""}
            disabled={disabled}
            onChange={(event) =>
              onChange({ ...value, headerRow: event.target.valueAsNumber || 0 })
            }
          />
        </div>
      </div>
      <p className="field-help">
        The selected worksheet and header row are explicit workflow settings.
        Rows above the header are excluded. The active worksheet is never
        guessed.
      </p>
      {sheet && !sheet.eligible && (
        <p className="danger-text">
          {failureMessage(sheet.error_code ?? "XLSX_SHEET_UNAVAILABLE")}
        </p>
      )}
      {sheet?.eligible && (
        <>
          <p className="field-help">
            {sheet.physical_row_count.toLocaleString()} physical rows ·{" "}
            {sheet.column_count} columns
            {sheet.truncated ? " · bounded sample shown" : ""}. This preview
            shows physical rows before interpreting headers.
          </p>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Physical row</th>
                  {Array.from({ length: sheet.column_count }, (_, index) => (
                    <th key={index} scope="col">
                      Column {index + 1}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {sheet.sample_rows.map((row) => (
                  <tr key={row.row_number}>
                    <th scope="row">
                      {row.row_number}
                      {row.row_number === value.headerRow ? " · header" : ""}
                    </th>
                    {row.cells.map((cell, index) => (
                      <td key={index}>{String(cell ?? "")}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
