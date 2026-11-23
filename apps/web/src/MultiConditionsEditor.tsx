import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { useState } from "react";
import { ConditionFieldPicker } from "./ConditionFieldPicker";
import { isObject, parseJson } from "./functionSchemas";
import { matchCases, type WorkflowNode } from "./graph";

type CaseDraft = { port: string; text: string; type: "text" | "json" };

export function MultiConditionsEditor({
  node,
  definition,
  disabled,
  onSave,
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onSave: (changes: Record<string, unknown>) => void;
}) {
  const saved = isObject(node.config.selector) ? node.config.selector : null;
  const advanced =
    saved &&
    (saved.optional || !["input", "node"].includes(String(saved.source)));
  const [source, setSource] = useState(
    saved?.source === "node" ? String(saved.node_id) : "",
  );
  const [pointer, setPointer] = useState(
    typeof saved?.pointer === "string" ? saved.pointer : "",
  );
  const [rows, setRows] = useState<CaseDraft[]>(() => {
    const cases = matchCases(node);
    return cases.length
      ? cases.map(({ port, value }) =>
          typeof value === "string"
            ? { port, text: value, type: "text" }
            : { port, text: JSON.stringify(value) ?? "", type: "json" },
        )
      : [
          { port: "case_1", text: "", type: "text" },
          { port: "case_2", text: "", type: "text" },
        ];
  });
  const [error, setError] = useState("");
  function update(port: string, changes: Partial<CaseDraft>) {
    setRows(
      rows.map((row) => (row.port === port ? { ...row, ...changes } : row)),
    );
  }
  function addCase() {
    let number = 1;
    // Keep connections to saved cases stable, including cases removed in this edit.
    const used = new Set([...rows, ...matchCases(node)].map((row) => row.port));
    while (used.has(`case_${number}`)) number++;
    setRows([...rows, { port: `case_${number}`, text: "", type: "text" }]);
  }
  return (
    <form
      className="node-config-form"
      aria-label="Multi-Conditions Node settings"
      onSubmit={(event) => {
        event.preventDefault();
        try {
          const selector = advanced
            ? saved
            : source
              ? { source: "node", node_id: source, pointer }
              : { source: "input", pointer };
          const cases = rows.map(({ port, text, type }) => {
            const value = type === "text" ? text : parseJson(text);
            if (
              value !== null &&
              !["string", "number", "boolean"].includes(typeof value)
            )
              throw new Error(
                "Use text, a number, a boolean or null for each case.",
              );
            return { port, value };
          });
          if (new Set(cases.map(({ value }) => value)).size !== cases.length)
            throw new Error("Enter distinct case values.");
          onSave({ selector, cases });
          setError("");
        } catch (problem) {
          setError(
            problem instanceof Error
              ? problem.message
              : "Review the case values.",
          );
        }
      }}
    >
      {!advanced ? (
        <ConditionFieldPicker
          node={node}
          definition={definition}
          source={source}
          pointer={pointer}
          disabled={disabled}
          onSource={setSource}
          onPointer={setPointer}
        />
      ) : (
        <p className="field-help">
          This node uses the selector from its workflow definition.
        </p>
      )}
      {rows.map((row, index) => (
        <fieldset key={row.port} disabled={disabled}>
          <legend>Case {index + 1}</legend>
          <label>
            Value type
            <select
              value={row.type}
              onChange={(event) =>
                update(row.port, {
                  type: event.target.value === "text" ? "text" : "json",
                })
              }
            >
              <option value="text">Text</option>
              <option value="json">JSON value</option>
            </select>
          </label>
          <label>
            Match value
            <input
              value={row.text}
              onChange={(event) =>
                update(row.port, { text: event.target.value })
              }
            />
          </label>
          <button
            type="button"
            className="text-link"
            disabled={
              rows.length < 2 ||
              definition.edges.some(
                (edge) => edge.from === node.id && edge.port === row.port,
              )
            }
            onClick={() =>
              setRows(rows.filter((item) => item.port !== row.port))
            }
          >
            Remove case {index + 1}
          </button>
        </fieldset>
      ))}
      <p className="field-help">
        Default runs when no case matches. Disconnect a route before removing
        its case.
      </p>
      {error && <p role="alert">{error}</p>}
      <div className="button-row">
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={disabled || rows.length >= 10}
          onClick={addCase}
        >
          Add case
        </button>
        <button
          type="submit"
          className="button button-small button-secondary"
          disabled={disabled}
        >
          Save cases
        </button>
      </div>
    </form>
  );
}
