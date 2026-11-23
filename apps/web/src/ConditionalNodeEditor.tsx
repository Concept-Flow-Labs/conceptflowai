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
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onSave: (condition: Record<string, unknown>) => void;
}) {
  const saved = isObject(node.config.condition) ? node.config.condition : {};
  const binding = saved.op === "exists" ? saved.value : saved.left;
  const literal =
    isObject(saved.right) && saved.right.source === "literal"
      ? saved.right.value
      : "";
  const simple =
    !node.config.condition ||
    (operators.some(([op]) => op === saved.op) &&
      isObject(binding) &&
      (binding.source === "input" || binding.source === "node") &&
      !binding.optional &&
      (saved.op === "exists" ||
        (isObject(saved.right) && saved.right.source === "literal")));
  const [source, setSource] = useState(
    isObject(binding) && binding.source === "node"
      ? String(binding.node_id)
      : "",
  );
  const [pointer, setPointer] = useState(
    isObject(binding) ? String(binding.pointer) : "",
  );
  const [op, setOp] = useState(String(saved.op ?? "eq"));
  const [value, setValue] = useState(
    typeof literal === "string" ? literal : JSON.stringify(literal),
  );
  const [valueType, setValueType] = useState(
    typeof literal === "string" ? "text" : "json",
  );
  const [expression, setExpression] = useState(JSON.stringify(saved, null, 2));
  const [error, setError] = useState("");
  return (
    <form
      className="node-config-form"
      aria-label="Conditional Node settings"
      onSubmit={(event) => {
        event.preventDefault();
        try {
          const left = source
            ? { source: "node", node_id: source, pointer }
            : { source: "input", pointer };
          const condition = simple
            ? op === "exists"
              ? { op, value: left }
              : {
                  op,
                  left,
                  right: {
                    source: "literal",
                    value: valueType === "text" ? value : parseJson(value),
                  },
                }
            : parseJson(expression);
          if (!isObject(condition))
            throw new Error("Enter a condition object.");
          onSave(condition);
          setError("");
        } catch (problem) {
          setError(
            problem instanceof Error
              ? problem.message
              : "Review this condition.",
          );
        }
      }}
    >
      {simple ? (
        <>
          <ConditionFieldPicker
            node={node}
            definition={definition}
            source={source}
            pointer={pointer}
            disabled={disabled}
            onSource={setSource}
            onPointer={setPointer}
          />
          <label>
            Condition
            <select
              disabled={disabled}
              value={op}
              onChange={(event) => setOp(event.target.value)}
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
                  onChange={(event) => setValueType(event.target.value)}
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
                  onChange={(event) => setValue(event.target.value)}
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
            onChange={(event) => setExpression(event.target.value)}
          />
        </label>
      )}
      {error && <p role="alert">{error}</p>}
      <button
        type="submit"
        className="button button-small button-secondary"
        disabled={disabled}
      >
        Save condition
      </button>
    </form>
  );
}
