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
  onDirty,
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onSave: (changes: Record<string, unknown>) => void;
  onDirty: (invalid: boolean) => void;
}) {
  const saved = isObject(node.config.selector) ? node.config.selector : null;
  const advanced =
    saved &&
    (saved.optional || !["input", "node"].includes(String(saved.source)));
  const savedFields = {
    source: saved?.source === "node" ? String(saved.node_id) : "",
    pointer: typeof saved?.pointer === "string" ? saved.pointer : "",
    rows: matchCases(node).map(({ port, value }): CaseDraft =>
      typeof value === "string"
        ? { port, text: value, type: "text" }
        : { port, text: JSON.stringify(value) ?? "", type: "json" },
    ),
  };
  const firstCase: CaseDraft = { port: "case_1", text: "", type: "text" };
  const [draft, setDraft] = useState({
    ...savedFields,
    rows: savedFields.rows.length ? savedFields.rows : [firstCase],
  });
  const { source, pointer, rows } = draft;
  const [error, setError] = useState("");
  function edit(changes: Partial<typeof draft>) {
    const next = { ...draft, ...changes };
    setDraft(next);
    try {
      const selector = advanced
        ? saved
        : next.source
          ? { source: "node", node_id: next.source, pointer: next.pointer }
          : { source: "input", pointer: next.pointer };
      const cases = next.rows.map(({ port, text, type }) => {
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
      onDirty(false);
    } catch (problem) {
      setError(
        problem instanceof Error ? problem.message : "Review the case values.",
      );
      onDirty(true);
    }
  }
  function update(port: string, changes: Partial<CaseDraft>) {
    edit({
      rows: rows.map((row) =>
        row.port === port ? { ...row, ...changes } : row,
      ),
    });
  }
  function addCase() {
    let number = 1;
    const used = new Set(rows.map((row) => row.port));
    while (used.has(`case_${number}`)) number++;
    edit({
      rows: [...rows, { port: `case_${number}`, text: "", type: "text" }],
    });
  }
  return (
    <div
      className="node-config-form"
      aria-label="Multi-Conditions Node settings"
    >
      {!advanced ? (
        <ConditionFieldPicker
          node={node}
          definition={definition}
          source={source}
          pointer={pointer}
          disabled={disabled}
          onSource={(source, pointer) => edit({ source, pointer })}
          onPointer={(pointer) => edit({ pointer })}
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
              edit({ rows: rows.filter((item) => item.port !== row.port) })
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
      {error && (
        <>
          <p role="alert">{error}</p>
          <button
            type="button"
            className="text-link"
            disabled={disabled}
            onClick={() => {
              setDraft({
                ...savedFields,
                rows: savedFields.rows.length ? savedFields.rows : [firstCase],
              });
              setError("");
              onDirty(false);
            }}
          >
            Discard invalid edit
          </button>
        </>
      )}
      <button
        type="button"
        className="button button-small button-secondary"
        disabled={disabled || rows.length >= 10}
        onClick={addCase}
      >
        Add case
      </button>
    </div>
  );
}
