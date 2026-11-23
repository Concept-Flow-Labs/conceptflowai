import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { isObject } from "./functionSchemas";
import {
  mergeNodeType,
  valueNode,
  valueSchema,
  type WorkflowNode,
} from "./graph";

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

export function ConditionFieldPicker({
  definition,
  node,
  source,
  pointer,
  disabled,
  onSource,
  onPointer,
}: {
  definition: WorkflowDefinition;
  node: WorkflowNode;
  source: string;
  pointer: string;
  disabled: boolean;
  onSource: (id: string) => void;
  onPointer: (pointer: string) => void;
}) {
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
    if (step && valueNode(step.type))
      sources.push({
        id: step.id,
        label: step.label,
        schema: valueSchema(step),
      });
    const earlier =
      step?.type === mergeNodeType ? step.config.branch_node_id : parent;
    parent = definition.edges.find((edge) => edge.to === earlier)?.from;
  }
  const options = fields(sources.find((entry) => entry.id === source)?.schema);
  const fieldPrefix = source ? "/value" : "";
  return (
    <>
      <label>
        Check a value from
        <select
          disabled={disabled}
          value={source}
          onChange={(event) => {
            onSource(event.target.value);
            onPointer(event.target.value ? "/value" : "");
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
          onChange={(event) => onPointer(event.target.value)}
        >
          {!options.some(
            (option) => fieldPrefix + option.pointer === pointer,
          ) && <option value={pointer}>{pointer || "Whole output"}</option>}
          {options.map((option) => (
            <option key={option.pointer} value={fieldPrefix + option.pointer}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
    </>
  );
}
