export interface ReportSettingsValue {
  name: string;
  groups: string[];
  groupingMode?: "groups" | "whole_file";
  aggregateVersion?: string;
  upgradeAggregation?: boolean;
  maxRows: number;
  sourceFormat?: "csv" | "xlsx";
  sheetName?: string;
  headerRow?: number;
}

export function PublishedExecutionNotice({
  available,
}: {
  available: boolean;
}) {
  return available ? null : (
    <p className="field-help danger-text" role="status">
      This published version cannot run with the installed steps. Review the
      saved draft and publish again before starting a report.
    </p>
  );
}

export function ReportSettings({
  value,
  disabled,
  onChange,
}: {
  value: ReportSettingsValue;
  disabled: boolean;
  onChange: (changes: Partial<ReportSettingsValue>) => void;
}) {
  const expanded = value.aggregateVersion === "1.1.0";
  const groupingMode =
    value.groupingMode ?? (value.groups.length ? "groups" : "whole_file");
  const canUseWholeFile = expanded || value.upgradeAggregation === true;
  return (
    <>
      <label htmlFor="report-format">Source format</label>
      <select
        id="report-format"
        disabled={disabled}
        value={value.sourceFormat ?? "csv"}
        onChange={(event) =>
          onChange({ sourceFormat: event.target.value as "csv" | "xlsx" })
        }
      >
        <option value="csv">CSV</option>
        <option value="xlsx">Excel workbook (.xlsx)</option>
      </select>
      {value.sourceFormat === "xlsx" && (
        <div className="settings-row">
          <div>
            <label htmlFor="report-sheet">Exact worksheet name</label>
            <input
              id="report-sheet"
              required
              maxLength={62}
              value={value.sheetName ?? ""}
              disabled={disabled}
              onChange={(event) => onChange({ sheetName: event.target.value })}
            />
          </div>
          <div>
            <label htmlFor="report-header">Header row (1–20)</label>
            <input
              id="report-header"
              type="number"
              min={1}
              max={20}
              required
              value={value.headerRow || ""}
              disabled={disabled}
              onChange={(event) =>
                onChange({ headerRow: event.target.valueAsNumber || 0 })
              }
            />
          </div>
        </div>
      )}
      <label htmlFor="report-name">Workflow name</label>
      <input
        id="report-name"
        value={value.name}
        onChange={(event) => onChange({ name: event.target.value })}
        required
        maxLength={200}
        disabled={disabled}
      />
      {!expanded && (
        <div className="field-help">
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={value.upgradeAggregation === true}
              disabled={disabled}
              onChange={(event) =>
                onChange({
                  upgradeAggregation: event.target.checked,
                  ...(!event.target.checked && groupingMode === "whole_file"
                    ? { groupingMode: "groups", groups: ["region"] }
                    : {}),
                })
              }
            />
            <span>
              Enable whole-file totals and Count nonempty in this draft
            </span>
          </label>
          <p>
            Existing calculations keep their current policies. Save and publish
            before running changed settings. Choose Count nonempty in the graph
            settings when needed.
          </p>
        </div>
      )}
      <label htmlFor="report-grouping-mode">Calculate totals</label>
      <select
        id="report-grouping-mode"
        disabled={disabled}
        value={groupingMode}
        onChange={(event) =>
          onChange(
            event.target.value === "whole_file"
              ? { groupingMode: "whole_file", groups: [] }
              : {
                  groupingMode: "groups",
                  groups: value.groups.length ? value.groups : ["region"],
                },
          )
        }
      >
        <option value="groups">Group by columns</option>
        <option value="whole_file" disabled={!canUseWholeFile}>
          All input rows (one totals row)
        </option>
      </select>
      <div className="settings-row">
        {groupingMode === "groups" ? (
          <fieldset disabled={disabled}>
            <legend>Group source data by</legend>
            {[
              ...new Set([...value.groups, "region", "product", "currency"]),
            ].map((group) => (
              <label className="checkbox-label" key={group}>
                <input
                  type="checkbox"
                  checked={value.groups.includes(group)}
                  disabled={disabled}
                  onChange={(event) =>
                    onChange({
                      groups: event.target.checked
                        ? [...value.groups, group]
                        : value.groups.filter((item) => item !== group),
                    })
                  }
                />
                <span>{group.slice(0, 1).toUpperCase() + group.slice(1)}</span>
              </label>
            ))}
            <p className="field-help">
              Use currency grouping when your file contains more than one
              currency.
            </p>
          </fieldset>
        ) : (
          <p className="field-help">
            Calculate one totals row from all rows received by the calculation.
            A preceding filter determines which rows arrive. Empty input and
            mixed currencies are rejected.
          </p>
        )}
        <div>
          <label htmlFor="max-rows">Maximum data rows</label>
          <input
            id="max-rows"
            type="number"
            min={1}
            max={10000}
            value={value.maxRows}
            disabled={disabled}
            onChange={(event) =>
              onChange({ maxRows: event.target.valueAsNumber })
            }
          />
          <p className="field-help">
            The reader validates the full file. An explicit filter may select
            rows before calculation.
          </p>
        </div>
      </div>
    </>
  );
}
