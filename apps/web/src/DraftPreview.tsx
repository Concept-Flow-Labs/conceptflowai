import { useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { commandIdentity, mutate, type CommandIdentity, type Run } from "./api";
import { useWorkspace } from "./App";
import { JsonInputForm } from "./FunctionFields";
import { valueIssues, valueNode } from "./functionSchemas";
import { commonResultStep, orderedNodes } from "./graph";
import { inputExample } from "./guidedWorkflow";
import { ErrorNotice } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function DraftPreview({
  workflowId,
  token,
  definition,
  canRunWholeDraft,
  disabled,
}: {
  workflowId: string;
  token: string;
  definition: WorkflowDefinition;
  canRunWholeDraft: boolean;
  disabled: boolean;
}) {
  const { session, workspace } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const navigate = useNavigate();
  const [inputs, setInputs] = useState<Record<string, unknown>>({});
  const [throughNodeId, setThroughNodeId] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const inputSchema = definition.input_schema;
  const steps = orderedNodes(definition).filter(
    (node) => valueNode(node.type) && commonResultStep(definition, node.id),
  );
  const scopeReady = throughNodeId
    ? steps.some((node) => node.id === throughNodeId)
    : canRunWholeDraft;
  const issues = valueIssues(inputSchema, inputs);
  const example = inputExample(inputSchema);
  const run = useMutation({
    mutationFn: async () => {
      if (disabled || !scopeReady || issues.length)
        throw new Error("Choose a preview scope and complete its inputs.");
      const isCurrent = capture();
      const body = {
        inputs,
        ...(throughNodeId ? { through_node_id: throughNodeId } : {}),
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify(body),
      );
      const { value } = await mutate<Run>(
        `/api/v1/workflows/${workflowId}/preview-run`,
        session.csrf_token,
        body,
        { token, key: identity.current.key },
      );
      return { value, isCurrent };
    },
    onSuccess: ({ value, isCurrent }) => {
      identity.current = null;
      if (isCurrent()) navigate(`/app/runs/${value.id}`);
    },
  });
  if (!steps.length && !canRunWholeDraft) return null;
  return (
    <details>
      <summary>Run draft preview</summary>
      <form
        className="node-config-form"
        onSubmit={(event) => {
          event.preventDefault();
          run.mutate();
        }}
      >
        <p className="field-help">
          Connector previews use approved read-only operations.
        </p>
        {steps.length > 0 && (
          <label>
            Preview scope
            <select
              value={throughNodeId}
              disabled={disabled || run.isPending}
              onChange={(event) => {
                setThroughNodeId(event.target.value);
                run.reset();
              }}
            >
              <option value="" disabled={!canRunWholeDraft}>
                {canRunWholeDraft ? "Whole draft" : "Choose a step"}
              </option>
              {steps.map((node) => (
                <option key={node.id} value={node.id}>
                  Run through {node.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <JsonInputForm
          schema={inputSchema}
          value={inputs}
          disabled={disabled || run.isPending}
          onChange={(value) => {
            setInputs(value);
            run.reset();
          }}
        />
        {!!issues.length && example && (
          <details>
            <summary>Example input</summary>
            <pre>{example}</pre>
          </details>
        )}
        <ErrorNotice error={run.error} />
        <button
          className="button button-secondary"
          disabled={disabled || run.isPending || !scopeReady || !!issues.length}
        >
          {run.isPending
            ? "Starting preview…"
            : throughNodeId
              ? "Run through step"
              : "Run draft"}
        </button>
      </form>
    </details>
  );
}
