import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { useState } from "react";
import { isObject, parseJson } from "./functionSchemas";
import { jsonNode, type WorkflowNode } from "./graph";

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

function fields(schema: unknown, path: string[] = [], pointer = "") {
  const options = [{ pointer, label: path.join(" / ") || "Whole value" }];
  if (isObject(schema) && isObject(schema.properties))
    for (const [name, child] of Object.entries(schema.properties)) {
      options.push(
        ...fields(
          child,
          [...path, name],
          `${pointer}/${name.replaceAll("~", "~0").replaceAll("/", "~1")}`,
        ),
      );
    }
  return options;
}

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
  const sources = [
    {
      id: "",
      label: "Workflow input",
      schema: definition.input_schema as unknown,
    },
  ];
  const seen = new Set([node.id]);
  let parent = definition.edges.find((edge) => edge.to === node.id)?.from;
  while (parent && !seen.has(parent)) {
    seen.add(parent);
    const step = definition.nodes.find((value) => value.id === parent);
    if (step && jsonNode(step.type))
      sources.push({
        id: step.id,
        label: step.label,
        schema: step.config.output_schema,
      });
    parent = definition.edges.find((edge) => edge.to === parent)?.from;
  }
  const options = fields(sources.find((entry) => entry.id === source)?.schema);
  const fieldPrefix = source ? "/value" : "";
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
          <label>
            Check a value from
            <select
              disabled={disabled}
              value={source}
              onChange={(event) => {
                setSource(event.target.value);
                setPointer(event.target.value ? "/value" : "");
              }}
            >
              {source && !sources.some((entry) => entry.id === source) && (
                <option value={source}>Unavailable step ({source})</option>
              )}
              {sources.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {entry.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Field
            <select
              disabled={disabled}
              value={pointer}
              onChange={(event) => setPointer(event.target.value)}
            >
              {!options.some(
                (option) => fieldPrefix + option.pointer === pointer,
              ) && <option value={pointer}>{pointer || "Whole output"}</option>}
              {options.map((option) => (
                <option
                  key={option.pointer}
                  value={fieldPrefix + option.pointer}
                >
                  {option.label}
                </option>
              ))}
            </select>
          </label>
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
