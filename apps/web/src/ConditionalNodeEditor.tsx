import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { useState } from "react";
import { isObject, parseJson } from "./functionSchemas";
import type { WorkflowNode } from "./graph";
import { ConditionFieldPicker } from "./ConditionFieldPicker";

const operators = [
  ["eq", "Equals"],
  ["ne", "Does not equal"],
  ["gt", "Greater than"],
  ["gte", "Greater than or equal to"],
  ["lt", "Less than"],
  ["lte", "Less than or equal to"],
  ["contains", "Contains"],
  ["exists", "Exists"],
] as const;

export function ConditionalNodeEditor({
  node,
  definition,
  disabled,
  onSave,
  onDirty,
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onSave: (condition: Record<string, unknown>) => void;
  onDirty: (invalid: boolean) => void;
}) {
  const saved = isObject(node.config.condition) ? node.config.condition : {};
  const binding = saved.op === "exists" ? saved.value : saved.left;
  const literal =
    isObject(saved.right) && saved.right.source === "literal"
      ? saved.right.value
      : "";
  const [simple] = useState(
    !node.config.condition ||
      (operators.some(([op]) => op === saved.op) &&
        isObject(binding) &&
        (binding.source === "input" || binding.source === "node") &&
        !binding.optional &&
        (saved.op === "exists" ||
          (isObject(saved.right) && saved.right.source === "literal"))),
  );
  const initial = {
    source:
      isObject(binding) && binding.source === "node"
        ? String(binding.node_id)
        : "",
    pointer: isObject(binding) ? String(binding.pointer) : "",
    op: String(saved.op ?? "eq"),
    value: typeof literal === "string" ? literal : JSON.stringify(literal),
    valueType: typeof literal === "string" ? "text" : "json",
    expression: JSON.stringify(saved, null, 2),
  };
  const [draft, setDraft] = useState(initial);
  const { source, pointer, op, value, valueType, expression } = draft;
  const [error, setError] = useState("");
  function edit(changes: Partial<typeof draft>) {
    const next = { ...draft, ...changes };
    setDraft(next);
    try {
      const left = next.source
        ? { source: "node", node_id: next.source, pointer: next.pointer }
        : { source: "input", pointer: next.pointer };
      const condition = simple
        ? next.op === "exists"
          ? { op: next.op, value: left }
          : {
              op: next.op,
              left,
              right: {
                source: "literal",
                value:
                  next.valueType === "text"
                    ? next.value
                    : parseJson(next.value),
              },
            }
        : parseJson(next.expression);
      if (!isObject(condition)) throw new Error("Enter a condition object.");
      onSave(condition);
      setError("");
      onDirty(false);
    } catch (problem) {
      setError(
        problem instanceof Error ? problem.message : "Review this condition.",
      );
      onDirty(true);
    }
  }
  return (
    <div className="node-config-form" aria-label="Conditional Node settings">
      {simple ? (
        <>
          <ConditionFieldPicker
            node={node}
            definition={definition}
            source={source}
            pointer={pointer}
            disabled={disabled}
            onSource={(source, pointer) => edit({ source, pointer })}
            onPointer={(pointer) => edit({ pointer })}
          />
          <label>
            Condition
            <select
              disabled={disabled}
              value={op}
              onChange={(event) => {
                const op = event.target.value;
                edit({
                  op,
                  valueType: ["gt", "gte", "lt", "lte"].includes(op)
                    ? "json"
                    : valueType,
                });
              }}
            >
              {operators.map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          {op !== "exists" && (
            <>
              <label>
                Comparison value type
                <select
                  disabled={disabled}
                  value={valueType}
                  onChange={(event) => edit({ valueType: event.target.value })}
                >
                  <option value="text">Text</option>
                  <option value="json">
                    JSON (number, boolean, null, array or object)
                  </option>
                </select>
              </label>
              <label>
                Comparison value
                <input
                  disabled={disabled}
                  value={value}
                  onChange={(event) => edit({ value: event.target.value })}
                />
              </label>
            </>
          )}
        </>
      ) : (
        <label>
          Condition JSON
          <textarea
            disabled={disabled}
            value={expression}
            onChange={(event) => edit({ expression: event.target.value })}
          />
        </label>
      )}
      {error && (
        <>
          <p role="alert">{error}</p>
          <button
            type="button"
            className="text-link"
            disabled={disabled}
            onClick={() => {
              setDraft(initial);
              setError("");
              onDirty(false);
            }}
          >
            Discard invalid edit
          </button>
        </>
      )}
    </div>
  );
}
