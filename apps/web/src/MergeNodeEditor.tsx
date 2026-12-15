import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { useState } from "react";
import { emptyObjectSchema, parseJson, schemaValid } from "./functionSchemas";
import { branchNode, type WorkflowNode } from "./graph";
import { mergeConfigurationOperations } from "./graphCommands";

export function MergeNodeEditor({
  node,
  definition,
  disabled,
  onSave,
  onDirty,
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onSave: (operations: ReturnType<typeof mergeConfigurationOperations>) => void;
  onDirty: (invalid: boolean) => void;
}) {
  const branch = String(node.config.branch_node_id ?? "");
  const savedSchema = JSON.stringify(
    node.config.value_schema ?? emptyObjectSchema,
    null,
    2,
  );
  const [schemaEdit, setSchemaEdit] = useState<{
    text: string;
    saved: string;
  }>();
  const schema =
    schemaEdit?.saved === savedSchema ? schemaEdit.text : savedSchema;
  const [error, setError] = useState("");
  const connected = definition.edges.some((edge) => edge.to === node.id);
  const candidates = definition.nodes.filter(
    (step) =>
      branchNode(step.type) &&
      (!step.config.merge_node_id || step.config.merge_node_id === node.id),
  );
  function edit(nextBranch: string, text?: string) {
    try {
      const parsed = text === undefined ? undefined : parseJson(text);
      if (parsed !== undefined && !schemaValid(parsed))
        throw new Error("Enter a supported output schema.");
      onSave(
        mergeConfigurationOperations(definition, node.id, nextBranch, parsed),
      );
      if (text !== undefined)
        setSchemaEdit({ text, saved: JSON.stringify(parsed, null, 2) });
      setError("");
      onDirty(false);
    } catch (problem) {
      if (text !== undefined) setSchemaEdit({ text, saved: savedSchema });
      setError(
        problem instanceof Error
          ? problem.message
          : "Review the merge settings.",
      );
      onDirty(text !== undefined);
    }
  }
  return (
    <div className="node-config-form" aria-label="Merge Node settings">
      <label>
        Branch to merge
        <select
          value={branch}
          disabled={disabled || connected || !!error}
          onChange={(event) => edit(event.target.value)}
        >
          <option value="" disabled>
            Choose a branch
          </option>
          {branch && !candidates.some((step) => step.id === branch) && (
            <option value={branch}>Unavailable branch</option>
          )}
          {candidates.map((step) => (
            <option key={step.id} value={step.id}>
              {step.label}
            </option>
          ))}
        </select>
      </label>
      <p className="field-help">
        Connect the end of each route. The merge starts with the first connected
        output’s schema.
      </p>
      <details>
        <summary>Output schema</summary>
        <label>
          Output schema JSON
          <textarea
            value={schema}
            disabled={disabled || !branch}
            onChange={(event) => edit(branch, event.target.value)}
            rows={5}
          />
        </label>
      </details>
      {error && (
        <>
          <p role="alert">{error}</p>
          <button
            type="button"
            className="text-link"
            disabled={disabled}
            onClick={() => {
              setSchemaEdit(undefined);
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
