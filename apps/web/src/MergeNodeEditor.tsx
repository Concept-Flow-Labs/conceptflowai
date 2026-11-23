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
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onSave: (operations: ReturnType<typeof mergeConfigurationOperations>) => void;
}) {
  const initialBranch = String(node.config.branch_node_id ?? "");
  const [branch, setBranch] = useState(initialBranch);
  const [schema, setSchema] = useState(
    JSON.stringify(node.config.value_schema ?? emptyObjectSchema, null, 2),
  );
  const [schemaEdited, setSchemaEdited] = useState(false);
  const [error, setError] = useState("");
  const connected = definition.edges.some((edge) => edge.to === node.id);
  const candidates = definition.nodes.filter(
    (step) =>
      branchNode(step.type) &&
      (!step.config.merge_node_id || step.config.merge_node_id === node.id),
  );
  return (
    <form
      className="node-config-form"
      aria-label="Merge Node settings"
      onSubmit={(event) => {
        event.preventDefault();
        try {
          const parsed = schemaEdited ? parseJson(schema) : undefined;
          if (parsed !== undefined && !schemaValid(parsed))
            throw new Error("Enter a supported output schema.");
          onSave(
            mergeConfigurationOperations(definition, node.id, branch, parsed),
          );
          setError("");
        } catch (problem) {
          setError(
            problem instanceof Error
              ? problem.message
              : "Review the merge settings.",
          );
        }
      }}
    >
      <label>
        Branch to merge
        <select
          value={branch}
          disabled={
            disabled ||
            (connected && candidates.some((step) => step.id === initialBranch))
          }
          onChange={(event) => setBranch(event.target.value)}
        >
          <option value="">Choose a branch</option>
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
            disabled={disabled}
            value={schema}
            onChange={(event) => {
              setSchema(event.target.value);
              setSchemaEdited(true);
            }}
            rows={5}
          />
        </label>
      </details>
      {error && <p role="alert">{error}</p>}
      <button
        type="submit"
        className="button button-small button-secondary"
        disabled={disabled || !branch}
      >
        Save merge
      </button>
    </form>
  );
}
