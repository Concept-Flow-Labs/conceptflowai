import { useState, type FormEvent } from "react";
import { filterConfigValid, type WorkflowNode } from "./graph";
import { ErrorNotice } from "./ui";

type MetricOperation =
  "sum" | "count" | "count_nonempty" | "min" | "max" | "average";
interface MetricForm {
  column: string;
  operation: MetricOperation;
  output: string;
}
interface FilterPredicateForm {
  column: string;
  type: string;
  operator: string;
  value: string;
}
export interface NodeConfigForm {
  requiredColumns: string;
  sheetName: string;
  headerRow: string;
  maxRows: string;
  groupBy: string;
  groupingMode: "groups" | "whole_file";
  metrics: MetricForm[];
  maxGroups: string;
  filterMode: string;
  predicates: FilterPredicateForm[];
}
const operations: MetricOperation[] = [
  "sum",
  "count",
  "count_nonempty",
  "min",
  "max",
  "average",
];
const textComparisons = ["eq", "ne", "contains"];
const decimalComparisons = ["eq", "ne", "lt", "lte", "gt", "gte"];
const comparisonNames: Record<string, string> = {
  eq: "Equals",
  ne: "Does not equal",
  contains: "Contains literal text",
  lt: "Less than",
  lte: "Less than or equal",
  gt: "Greater than",
  gte: "Greater than or equal",
};
const columns = (value: unknown) =>
  Array.isArray(value)
    ? value
        .filter((item): item is string => typeof item === "string")
        .join(", ")
    : "";

export function nodeConfigForm(node: WorkflowNode): NodeConfigForm {
  const metrics = Array.isArray(node.config.metrics) ? node.config.metrics : [];
  const predicates = Array.isArray(node.config.predicates)
    ? node.config.predicates
    : [];
  return {
    requiredColumns: columns(node.config.required_columns),
    sheetName:
      typeof node.config.sheet_name === "string" ? node.config.sheet_name : "",
    headerRow: String(node.config.header_row ?? 1),
    maxRows: String(node.config.max_rows ?? 10000),
    groupBy: columns(node.config.group_by),
    groupingMode:
      Array.isArray(node.config.group_by) && !node.config.group_by.length
        ? "whole_file"
        : "groups",
    metrics: metrics
      .filter((item) => typeof item === "object" && item !== null)
      .map((item) => {
        const value = item as Record<string, unknown>;
        return {
          column: typeof value.column === "string" ? value.column : "",
          operation: operations.includes(value.operation as MetricOperation)
            ? (value.operation as MetricOperation)
            : "sum",
          output: typeof value.output === "string" ? value.output : "",
        };
      }),
    maxGroups: String(node.config.max_output_rows ?? 1000),
    filterMode: typeof node.config.mode === "string" ? node.config.mode : "all",
    predicates: predicates
      .filter((item) => typeof item === "object" && item !== null)
      .map((item) => {
        const predicate = item as Record<string, unknown>;
        return {
          column: typeof predicate.column === "string" ? predicate.column : "",
          type: typeof predicate.type === "string" ? predicate.type : "",
          operator:
            typeof predicate.operator === "string" ? predicate.operator : "",
          value: typeof predicate.value === "string" ? predicate.value : "",
        };
      }),
  };
}
function names(value: string): string[] {
  return value
    .split(",")
    .map((name) => name.trim())
    .filter(Boolean);
}
function sheetName(value: string): string {
  if (!value || Array.from(value).length > 31)
    throw new Error("Enter the exact worksheet name (1–31 characters).");
  return value;
}
function whole(value: string, maximum: number): number {
  if (!/^\d+$/.test(value) || Number(value) < 1 || Number(value) > maximum)
    throw new Error(
      `Enter a whole number from 1 to ${maximum.toLocaleString()}.`,
    );
  return Number(value);
}
export function nodeConfigChanges(
  type: string,
  form: NodeConfigForm,
  typeVersion = "1.0.0",
): Record<string, unknown> {
  if (type === "table.filter") {
    const config = {
      mode: form.filterMode,
      predicates: form.predicates.map((predicate) => ({ ...predicate })),
    };
    if (!filterConfigValid(config))
      throw new Error(
        "Use 1–20 text or exact decimal conditions with an exact column name and supported comparison. Decimal values use plain digits with an optional sign and fraction; dates and skip rules are unavailable.",
      );
    return { ...config };
  }
  if (["file.read_csv", "file.read_xlsx"].includes(type))
    return {
      ...(type === "file.read_xlsx"
        ? {
            sheet_name: sheetName(form.sheetName),
            header_row: whole(form.headerRow, 20),
          }
        : {}),
      required_columns: names(form.requiredColumns),
      max_rows: whole(form.maxRows, 10000),
    };
  if (type === "table.aggregate") {
    const expanded = typeVersion === "1.1.0";
    if (
      !expanded &&
      (form.groupingMode === "whole_file" ||
        form.metrics.some((metric) => metric.operation === "count_nonempty"))
    )
      throw new Error(
        "Enable whole-file totals and Count nonempty for this draft first.",
      );
    const grouping =
      form.groupingMode === "whole_file" ? [] : names(form.groupBy);
    if (form.groupingMode === "groups" && !grouping.length)
      throw new Error("Choose a grouping column, or select All input rows.");
    return {
      group_by: grouping,
      metrics: form.metrics.map((metric) => ({
        ...metric,
        column: metric.column.trim(),
        output: metric.output.trim(),
      })),
      max_output_rows: whole(form.maxGroups, 1000),
    };
  }
  return {};
}

export function NodeConfigEditor({
  node,
  disabled,
  onApply,
  onDirty,
  onUpgrade,
}: {
  node: WorkflowNode;
  disabled: boolean;
  onApply: (changes: Record<string, unknown>) => void;
  onDirty: (dirty: boolean) => void;
  onUpgrade?: () => void;
}) {
  const [form, setForm] = useState(() => nodeConfigForm(node));
  const [changed, setChanged] = useState(false);
  const [error, setError] = useState<unknown>(null);
  function change(changes: Partial<NodeConfigForm>) {
    setForm({ ...form, ...changes });
    setChanged(true);
    onDirty(true);
    setError(null);
  }
  function metric(index: number, changes: Partial<MetricForm>) {
    change({
      metrics: form.metrics.map((item, position) =>
        position === index ? { ...item, ...changes } : item,
      ),
    });
  }
  function predicate(index: number, changes: Partial<FilterPredicateForm>) {
    change({
      predicates: form.predicates.map((item, position) =>
        position === index ? { ...item, ...changes } : item,
      ),
    });
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    try {
      onApply(nodeConfigChanges(node.type, form, node.type_version));
      setChanged(false);
      onDirty(false);
      setError(null);
    } catch (failure) {
      setError(failure);
    }
  }
  if (node.type === "report.render_pdf")
    return (
      <p className="field-help">
        Uses the installed Sales digest v1 template, with at most 12 columns
        including grouping columns and metrics. Connect a metrics output to this
        step. Authored HTML and remote templates are unavailable.
      </p>
    );
  if (node.type === "artifact.output")
    return (
      <p className="field-help">
        Connect a PDF artifact, then select this step as the report result
        below.
      </p>
    );
  return (
    <form onSubmit={submit} className="node-config-form">
      <fieldset disabled={disabled}>
        <legend className="sr-only">Step configuration</legend>
        {["file.read_csv", "file.read_xlsx"].includes(node.type) ? (
          <>
            {node.type === "file.read_xlsx" && (
              <>
                <label htmlFor="node-sheet">Exact worksheet name</label>
                <input
                  id="node-sheet"
                  value={form.sheetName}
                  maxLength={62}
                  required
                  onChange={(event) =>
                    change({ sheetName: event.target.value })
                  }
                />
                <label htmlFor="node-header">Header row (1–20)</label>
                <input
                  id="node-header"
                  type="number"
                  min={1}
                  max={20}
                  required
                  value={form.headerRow}
                  onChange={(event) =>
                    change({ headerRow: event.target.value })
                  }
                />
                <p className="field-help">
                  Choose a named worksheet and physical header row explicitly.
                  Inspect a workbook on the report page.
                </p>
              </>
            )}
            <label htmlFor="node-columns">Required source columns</label>
            <input
              id="node-columns"
              value={form.requiredColumns}
              onChange={(event) =>
                change({ requiredColumns: event.target.value })
              }
              maxLength={10000}
            />
            <p className="field-help">
              Separate column names with commas. Uses the CSV or XLSX selected
              on the report page.
            </p>
            <label htmlFor="node-max-rows">Maximum input rows</label>
            <input
              id="node-max-rows"
              type="number"
              min={1}
              max={10000}
              value={form.maxRows}
              onChange={(event) => change({ maxRows: event.target.value })}
              required
            />
          </>
        ) : node.type === "table.filter" ? (
          <>
            <label htmlFor="filter-mode">Keep rows matching</label>
            <select
              id="filter-mode"
              value={form.filterMode}
              onChange={(event) => change({ filterMode: event.target.value })}
            >
              <option value="all">All conditions</option>
              <option value="any">Any condition</option>
            </select>
            <p className="field-help">
              Compare literal text or exact decimal values. Every numeric
              condition is checked across all rows before matching. Blank or
              malformed numeric cells stop the run, including in rows that would
              be excluded. Date filtering and skip rules are unavailable.
            </p>
            <div className="metric-editors">
              {form.predicates.map((item, index) => (
                <fieldset className="metric-editor" key={index}>
                  <legend>Condition {index + 1}</legend>
                  <label htmlFor={`filter-column-${index}`}>
                    Exact source column
                  </label>
                  <textarea
                    id={`filter-column-${index}`}
                    rows={1}
                    style={{ minHeight: "var(--control-height)" }}
                    required
                    maxLength={400}
                    value={item.column}
                    onChange={(event) =>
                      predicate(index, { column: event.target.value })
                    }
                  />
                  <label htmlFor={`filter-type-${index}`}>Compare as</label>
                  <select
                    id={`filter-type-${index}`}
                    value={item.type}
                    onChange={(event) => {
                      const type = event.target.value;
                      const allowed =
                        type === "text" ? textComparisons : decimalComparisons;
                      predicate(index, {
                        type,
                        operator: allowed.includes(item.operator)
                          ? item.operator
                          : "eq",
                      });
                    }}
                  >
                    {!["text", "decimal"].includes(item.type) && (
                      <option value={item.type} disabled>
                        Choose a comparison type
                      </option>
                    )}
                    <option value="text">Text (case-sensitive)</option>
                    <option value="decimal">Exact decimal</option>
                  </select>
                  <label htmlFor={`filter-operator-${index}`}>Comparison</label>
                  <select
                    id={`filter-operator-${index}`}
                    value={item.operator}
                    onChange={(event) =>
                      predicate(index, { operator: event.target.value })
                    }
                  >
                    {!(
                      item.type === "text"
                        ? textComparisons
                        : decimalComparisons
                    ).includes(item.operator) && (
                      <option value={item.operator} disabled>
                        Choose a comparison
                      </option>
                    )}
                    {(item.type === "text"
                      ? textComparisons
                      : decimalComparisons
                    ).map((operator) => (
                      <option key={operator} value={operator}>
                        {comparisonNames[operator]}
                      </option>
                    ))}
                  </select>
                  <label htmlFor={`filter-value-${index}`}>
                    {item.type === "decimal"
                      ? "Exact decimal value"
                      : "Literal text value"}
                  </label>
                  <textarea
                    id={`filter-value-${index}`}
                    rows={2}
                    style={{ minHeight: "3rem" }}
                    maxLength={item.type === "decimal" ? 80 : 20000}
                    required={item.type === "decimal"}
                    inputMode={item.type === "decimal" ? "decimal" : undefined}
                    value={item.value}
                    onChange={(event) =>
                      predicate(index, { value: event.target.value })
                    }
                  />
                  <p className="field-help">
                    {item.type === "decimal"
                      ? "Use plain decimal digits without separators, currency symbols or exponent notation. Values stay exact."
                      : "Spaces, case and empty text are significant. Contains with an empty value matches every row; no patterns or expressions are evaluated."}
                  </p>
                  <button
                    className="text-link"
                    type="button"
                    disabled={form.predicates.length <= 1}
                    onClick={() =>
                      change({
                        predicates: form.predicates.filter(
                          (_, position) => position !== index,
                        ),
                      })
                    }
                  >
                    Remove condition {index + 1}
                  </button>
                </fieldset>
              ))}
            </div>
            <button
              className="button button-small button-secondary"
              type="button"
              disabled={form.predicates.length >= 20}
              onClick={() =>
                change({
                  predicates: [
                    ...form.predicates,
                    { column: "", type: "text", operator: "eq", value: "" },
                  ],
                })
              }
            >
              Add condition
            </button>
          </>
        ) : (
          <>
            {node.type_version === "1.0.0" && onUpgrade && (
              <div className="notice notice-info">
                <div>
                  <p>
                    Enable whole-file totals and Count nonempty in this draft.
                    Existing calculations keep their current policies. Save and
                    publish before running the changed workflow.
                  </p>
                  <button
                    className="button button-secondary"
                    type="button"
                    disabled={disabled || changed}
                    onClick={onUpgrade}
                  >
                    Enable expanded calculations
                  </button>
                </div>
              </div>
            )}
            <label htmlFor="node-grouping-mode">Calculate totals</label>
            <select
              id="node-grouping-mode"
              value={form.groupingMode}
              onChange={(event) =>
                change({
                  groupingMode: event.target.value as "groups" | "whole_file",
                })
              }
            >
              <option value="groups">Group by columns</option>
              <option
                value="whole_file"
                disabled={node.type_version !== "1.1.0"}
              >
                All input rows (one totals row)
              </option>
            </select>
            {form.groupingMode === "groups" ? (
              <>
                <label htmlFor="node-grouping">Group by columns</label>
                <input
                  id="node-grouping"
                  value={form.groupBy}
                  onChange={(event) => change({ groupBy: event.target.value })}
                  maxLength={10000}
                />
                <p className="field-help">
                  Comma-separated. Include currency when combining files with
                  multiple currency codes. The PDF supports at most 12 total
                  columns, including these grouping columns and metrics.
                </p>
              </>
            ) : (
              <p className="field-help">
                Calculate one totals row from all rows received by this step. A
                preceding filter determines which rows arrive. Empty input and
                mixed currencies are rejected.
              </p>
            )}
            <div className="metric-editors">
              {form.metrics.map((item, index) => (
                <fieldset className="metric-editor" key={index}>
                  <legend>Metric {index + 1}</legend>
                  <label htmlFor={`metric-column-${index}`}>
                    Source column
                  </label>
                  <input
                    id={`metric-column-${index}`}
                    value={item.column}
                    maxLength={200}
                    onChange={(event) =>
                      metric(index, { column: event.target.value })
                    }
                  />
                  <label htmlFor={`metric-operation-${index}`}>
                    Calculation
                  </label>
                  <select
                    id={`metric-operation-${index}`}
                    value={item.operation}
                    onChange={(event) =>
                      metric(index, {
                        operation: event.target.value as MetricOperation,
                      })
                    }
                  >
                    {operations
                      .filter(
                        (operation) =>
                          operation !== "count_nonempty" ||
                          node.type_version === "1.1.0",
                      )
                      .map((operation) => (
                        <option key={operation} value={operation}>
                          {operation === "average"
                            ? "Average (exact finite decimal)"
                            : operation === "count_nonempty"
                              ? "Count nonempty"
                              : operation === "count"
                                ? "Count (reject empty)"
                                : operation.slice(0, 1).toUpperCase() +
                                  operation.slice(1)}
                        </option>
                      ))}
                  </select>
                  <label htmlFor={`metric-output-${index}`}>
                    Result column name
                  </label>
                  <input
                    id={`metric-output-${index}`}
                    value={item.output}
                    maxLength={100}
                    onChange={(event) =>
                      metric(index, { output: event.target.value })
                    }
                  />
                  <button
                    className="text-link"
                    type="button"
                    onClick={() =>
                      change({
                        metrics: form.metrics.filter(
                          (_, position) => position !== index,
                        ),
                      })
                    }
                  >
                    Remove metric {index + 1}
                  </button>
                </fieldset>
              ))}
            </div>
            <button
              className="button button-small button-secondary"
              type="button"
              disabled={form.metrics.length >= 20}
              onClick={() =>
                change({
                  metrics: [
                    ...form.metrics,
                    {
                      column: "",
                      operation: "sum",
                      output: `metric_${form.metrics.length + 1}`,
                    },
                  ],
                })
              }
            >
              Add metric
            </button>
            <label htmlFor="node-max-groups">Maximum result rows</label>
            <input
              id="node-max-groups"
              type="number"
              min={1}
              max={1000}
              value={form.maxGroups}
              onChange={(event) => change({ maxGroups: event.target.value })}
              required
            />
            <p className="field-help">
              Count rejects empty metric cells.
              {node.type_version === "1.1.0" &&
                " Count nonempty skips empty or whitespace-only cells and counts zero."}{" "}
              Other numeric calculations reject empty or malformed values.
              Decimal calculations never silently round or convert currencies.
            </p>
          </>
        )}
        <button className="button button-wide" disabled={!changed}>
          Apply step settings
        </button>
        {changed && (
          <button
            className="button button-secondary button-wide"
            type="button"
            onClick={() => {
              setForm(nodeConfigForm(node));
              setChanged(false);
              onDirty(false);
              setError(null);
            }}
          >
            Discard step edits
          </button>
        )}
      </fieldset>
      <ErrorNotice error={error} />
    </form>
  );
}
