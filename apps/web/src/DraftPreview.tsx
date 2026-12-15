import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  activeRun,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type Run,
} from "./api";
import { useWorkspace } from "./App";
import { JsonInputForm } from "./FunctionFields";
import { valueIssues, valueNode } from "./functionSchemas";
import { commonResultStep, orderedNodes } from "./graph";
import { inputExample } from "./guidedWorkflow";
import { ErrorNotice, Status } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function DraftPreview({
  workflowId,
  token,
  definition,
  canRunWholeDraft,
  disabled,
  hasPendingStepEdits = false,
}: {
  workflowId: string;
  token: string;
  definition: WorkflowDefinition;
  canRunWholeDraft: boolean;
  disabled: boolean;
  hasPendingStepEdits?: boolean;
}) {
  const { session, workspace } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const navigate = useNavigate();
  const client = useQueryClient();
  const [preview, setPreview] = useState<{
    runId: string;
    source: WorkflowDefinition;
  }>();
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
  const result = useQuery({
    queryKey: ["run", preview?.runId],
    enabled: !!preview,
    queryFn: () => request<Run>(`/api/v1/runs/${preview?.runId}`),
    refetchInterval: (query) =>
      query.state.data && activeRun(query.state.data.value.state)
        ? 1500
        : false,
  });
  const running = !!result.data && activeRun(result.data.value.state);
  const run = useMutation({
    mutationFn: async () => {
      if (
        disabled ||
        hasPendingStepEdits ||
        running ||
        !scopeReady ||
        issues.length
      )
        throw new Error("Choose a preview scope and complete its inputs.");
      const isCurrent = capture();
      const body = {
        inputs,
        ...(throughNodeId ? { through_node_id: throughNodeId } : {}),
        ...(!workflowId ? { definition } : {}),
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify(body),
      );
      const response = await mutate<Run>(
        workflowId
          ? `/api/v1/workflows/${workflowId}/preview-run`
          : `/api/v1/workspaces/${workspace.id}/preview-run`,
        session.csrf_token,
        body,
        { ...(workflowId ? { token } : {}), key: identity.current.key },
      );
      return { response, isCurrent, source: definition };
    },
    onSuccess: ({ response, isCurrent, source }) => {
      identity.current = null;
      if (!isCurrent()) return;
      if (workflowId) navigate(`/app/runs/${response.value.id}`);
      else {
        client.setQueryData(["run", response.value.id], response);
        setPreview({ runId: response.value.id, source });
      }
    },
  });
  if (!steps.length && !canRunWholeDraft) return null;
  return (
    <details>
      <summary>{workflowId ? "Run draft preview" : "Test workflow"}</summary>
      <form
        className="node-config-form"
        onSubmit={(event) => {
          event.preventDefault();
          run.mutate();
        }}
      >
        {hasPendingStepEdits && (
          <p className="field-help">
            Fix or discard the incomplete edit to run a preview.
          </p>
        )}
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
                {canRunWholeDraft
                  ? workflowId
                    ? "Whole draft"
                    : "Whole workflow"
                  : "Choose a step"}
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
          disabled={
            disabled ||
            hasPendingStepEdits ||
            run.isPending ||
            running ||
            !scopeReady ||
            !!issues.length
          }
        >
          {run.isPending
            ? "Starting preview…"
            : throughNodeId
              ? "Run through step"
              : workflowId
                ? "Run draft"
                : "Run preview"}
        </button>
      </form>
      <ErrorNotice error={result.error} onRetry={() => void result.refetch()} />
      {preview && result.data && (
        <div className="node-config-form">
          <div role="status">
            <Status state={result.data.value.state} />
          </div>
          {preview.source !== definition && (
            <p>These results use an earlier version of this workflow.</p>
          )}
          {result.data.value.error_code && (
            <p>{result.data.value.error_code}</p>
          )}
          {result.data.value.outputs && (
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {JSON.stringify(result.data.value.outputs, null, 2)}
            </pre>
          )}
          <Link
            to={`/app/runs/${preview.runId}`}
            target="_blank"
            rel="noopener"
          >
            Open preview details in a new tab
          </Link>
        </div>
      )}
    </details>
  );
}
