import { useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { useWorkspace } from "./App";
import type { useAiSettings } from "./AiSettings";
import {
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type Versioned,
} from "./api";
import {
  planningActive,
  planningCanApply,
  planningQuestionsReady,
  type PlanningCreateRequest,
  type PlanningJob,
} from "./planning";
import {
  branchNode,
  branchRoutes,
  controlNode,
  joinNodeType,
  fieldMappingNodeType,
  type WorkflowNode,
} from "./graph";
import { isObject } from "./functionSchemas";
import { ErrorNotice } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function WorkflowGeneration({
  workflowId,
  draftToken,
  unsavedDefinition,
  disabled,
  nodes,
  ai,
  onApply,
}: {
  workflowId: string;
  draftToken: string;
  unsavedDefinition?: WorkflowDefinition;
  disabled: boolean;
  nodes: WorkflowNode[];
  ai: ReturnType<typeof useAiSettings>;
  onApply: (
    job: Versioned<PlanningJob>,
    source?: WorkflowDefinition,
  ) => Promise<unknown>;
}) {
  const { session, workspace } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const [prompt, setPrompt] = useState("");
  const [mode, setMode] = useState<"workflow" | "insert" | "edit">("workflow");
  const [nodeId, setNodeId] = useState("");
  const [port, setPort] = useState("");
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const selectedNode = nodes.find((node) => node.id === nodeId);
  const routes =
    selectedNode && branchNode(selectedNode.type)
      ? branchRoutes(selectedNode)
      : [{ id: "success", name: "Success" }];
  const selectedPort =
    routes.find((route) => route.id === port)?.id ?? routes[0]?.id;
  const storageKey = `conceptflow.authoring.${session.user_id}.${workflowId}`;
  const [jobId, setJobId] = useState(() => {
    if (!workflowId) return "";
    try {
      return window.sessionStorage.getItem(storageKey) ?? "";
    } catch {
      return "";
    }
  });
  const [submittedDefinition, setSubmittedDefinition] =
    useState<WorkflowDefinition>();
  const [applied, setApplied] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const job = useQuery({
    queryKey: ["workflow-generation", jobId],
    enabled: !!jobId,
    queryFn: () => request<PlanningJob>(`/api/v1/planning/jobs/${jobId}`),
    refetchInterval: (query) =>
      query.state.data && planningActive(query.state.data.value.state)
        ? 500
        : false,
  });
  const current = job.data?.value;
  const active =
    !!jobId && (job.isPending || (!!current && planningActive(current.state)));
  const questions = current?.result?.questions ?? [];
  const contextReady = unsavedDefinition
    ? unsavedDefinition === submittedDefinition
    : !!draftToken;
  const canGenerate = !!unsavedDefinition || (!!workflowId && !!draftToken);
  const generate = useMutation({
    mutationFn: async (clarify: boolean) => {
      if (disabled || !canGenerate || ai.blocker || !ai.provider || !ai.model)
        throw new Error(
          "Finish any open edits and configure an AI provider first.",
        );
      const isCurrent = capture();
      if (clarify && !contextReady)
        throw new Error("Generate again for the current workflow.");
      if (clarify && !planningQuestionsReady(questions, answers))
        throw new Error("Answer the displayed questions.");
      if (!clarify && mode !== "workflow" && !selectedNode)
        throw new Error("Choose a step on the current draft.");
      const request: PlanningCreateRequest = {
        purpose: "workflow_authoring",
        ...(unsavedDefinition
          ? { unsaved_definition: unsavedDefinition }
          : { workflow_id: workflowId, draft_edit_token: draftToken }),
        prompt: prompt.trim(),
        provider: ai.provider.id,
        model: ai.model.id,
        allow_external_processing: ai.allowExternal,
        ...(mode !== "workflow" && selectedNode
          ? {
              graph_mode: mode,
              node_id: selectedNode.id,
              ...(mode === "insert" ? { graph_port: selectedPort } : {}),
            }
          : {}),
      };
      const path = clarify
        ? `/api/v1/planning/jobs/${jobId}/clarify`
        : `/api/v1/workspaces/${workspace.id}/planning/jobs`;
      const body = clarify
        ? {
            answers: questions
              .filter((question) => answers[question.id]?.trim())
              .map((question) => ({
                question_id: question.id,
                value: answers[question.id].trim(),
              })),
          }
        : request;
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([path, body]),
      );
      const { value } = await mutate<PlanningJob>(
        path,
        session.csrf_token,
        body,
        { key: identity.current.key },
      );
      return {
        value,
        isCurrent,
        source: clarify ? submittedDefinition : unsavedDefinition,
      };
    },
    onSuccess: ({ value, isCurrent, source }) => {
      if (!isCurrent()) return;
      identity.current = null;
      setAnswers({});
      try {
        if (workflowId) window.sessionStorage.setItem(storageKey, value.id);
      } catch {
        // Keep polling in memory if storage is unavailable.
      }
      setSubmittedDefinition(source);
      setJobId(value.id);
    },
  });
  const cancel = useMutation({
    mutationFn: async () => {
      if (!job.data || !current || !planningActive(current.state)) return;
      await mutate(
        `/api/v1/planning/jobs/${current.id}/cancel`,
        session.csrf_token,
        undefined,
        { token: job.data.etag ?? `"${current.state_version}"` },
      );
      await job.refetch();
    },
  });
  const proposal = current?.result?.proposal;
  const applicable =
    !!current &&
    planningCanApply(current) &&
    contextReady &&
    proposal?.draft_edit_token === (unsavedDefinition ? null : draftToken) &&
    current.id !== applied;
  const apply = useMutation({
    mutationFn: async () => {
      if (disabled || !job.data || !applicable)
        throw new Error("Generate a proposal for the current workflow.");
      await onApply(job.data, submittedDefinition);
      return job.data.value.id;
    },
    onSuccess: setApplied,
  });
  const busy = active || generate.isPending || apply.isPending;
  const definition = proposal?.definition as WorkflowDefinition | undefined;
  const labels = new Map(
    definition?.nodes.map((node) => [node.id, node.label]),
  );
  const actionRequirements = definition?.ui?.action_requirements;
  return (
    <details
      className="node-config-form"
      open={unsavedDefinition ? true : undefined}
    >
      <summary>Describe a workflow or step</summary>
      <form
        className="node-config-form"
        onSubmit={(event) => {
          event.preventDefault();
          generate.mutate(false);
        }}
      >
        <label>
          What to change
          <select
            value={mode}
            disabled={busy}
            onChange={(event) => {
              const next = event.target.value;
              if (next === "workflow" || next === "insert" || next === "edit")
                setMode(next);
            }}
          >
            <option value="workflow">Entire workflow</option>
            <option value="insert" disabled={!nodes.length}>
              Add after a step
            </option>
            <option value="edit" disabled={!nodes.length}>
              Edit a step
            </option>
          </select>
        </label>
        {mode !== "workflow" && (
          <label>
            Step
            <select
              value={selectedNode?.id ?? ""}
              disabled={busy}
              onChange={(event) => {
                setNodeId(event.target.value);
                setPort("");
              }}
            >
              <option value="">Choose a step</option>
              {nodes.map((node) => (
                <option key={node.id} value={node.id}>
                  {node.label}
                </option>
              ))}
            </select>
          </label>
        )}
        {mode === "insert" && routes.length > 1 && (
          <label>
            Route
            <select
              value={selectedPort ?? ""}
              disabled={busy}
              onChange={(event) => setPort(event.target.value)}
            >
              {routes.map((route) => (
                <option key={route.id} value={route.id}>
                  {route.name}
                </option>
              ))}
            </select>
          </label>
        )}
        <label>
          {mode === "edit"
            ? "Describe the change"
            : "Describe what should happen"}
          <textarea
            required
            maxLength={6000}
            rows={4}
            value={prompt}
            disabled={busy}
            onChange={(event) => setPrompt(event.target.value)}
          />
        </label>
        <p className="field-help">
          The selected provider receives your instructions and the workflow’s
          step names, routes, rules, and schemas. A selected step’s instructions
          may also be included.
        </p>
        {(!canGenerate || disabled) && (
          <p className="field-help">
            {unsavedDefinition
              ? "Finish any open step edits to generate a proposal."
              : "Save the draft and finish any open step edits to generate a proposal."}
          </p>
        )}
        <div className="button-row">
          <button
            className="button button-small"
            disabled={
              disabled ||
              !canGenerate ||
              busy ||
              !!ai.blocker ||
              !prompt.trim() ||
              (mode !== "workflow" && !selectedNode)
            }
          >
            Generate proposal
          </button>
          {active && current && (
            <button
              type="button"
              className="button button-small button-secondary"
              disabled={cancel.isPending}
              onClick={() => cancel.mutate()}
            >
              Cancel generation
            </button>
          )}
        </div>
      </form>
      {busy && (
        <p role="status">
          {apply.isPending ? "Applying proposal…" : "Generating a proposal…"}
        </p>
      )}
      <ErrorNotice
        error={generate.error || job.error || apply.error || cancel.error}
      />
      {current?.error_code && (
        <p role="alert">
          Generation ended with {current.error_code}. Review the instructions
          and retry.
        </p>
      )}
      {current?.result && (
        <div>
          <p>{current.result.summary}</p>
          {[...current.result.blockers, ...current.result.assumptions].map(
            (item, index) => (
              <p key={index}>{item}</p>
            ),
          )}
        </div>
      )}
      {questions.length > 0 && (
        <div className="node-config-form">
          {!contextReady && <p>Generate again for the current workflow.</p>}
          {questions.map((question) => (
            <label key={question.id}>
              {question.label}
              {question.choices.length ? (
                <select
                  disabled={busy}
                  value={answers[question.id] ?? ""}
                  onChange={(event) =>
                    setAnswers({
                      ...answers,
                      [question.id]: event.target.value,
                    })
                  }
                >
                  <option value="">Choose an answer</option>
                  {question.choices.map((choice) => (
                    <option key={choice}>{choice}</option>
                  ))}
                </select>
              ) : (
                <input
                  maxLength={1000}
                  disabled={busy}
                  value={answers[question.id] ?? ""}
                  onChange={(event) =>
                    setAnswers({
                      ...answers,
                      [question.id]: event.target.value,
                    })
                  }
                />
              )}
            </label>
          ))}
          <button
            className="button button-small"
            type="button"
            disabled={
              disabled ||
              busy ||
              !contextReady ||
              !!ai.blocker ||
              !planningQuestionsReady(questions, answers)
            }
            onClick={() => generate.mutate(true)}
          >
            Submit answers
          </button>
        </div>
      )}
      {definition &&
        current?.id !== applied &&
        !current?.applied_workflow_id && (
          <div>
            <h3>Proposed steps and routes</h3>
            <ul>
              {definition.nodes.map((node) => (
                <li key={node.id}>
                  <strong>{node.label}</strong>
                  {definition.edges
                    .filter((edge) => edge.from === node.id)
                    .map((edge) => (
                      <div key={`${edge.port}:${edge.to}`}>
                        {edge.port} → {labels.get(edge.to)}
                      </div>
                    ))}
                  {controlNode(node.type) && (
                    <details>
                      <summary>
                        {branchNode(node.type)
                          ? "Routing rule"
                          : node.type === joinNodeType
                            ? "Join settings"
                            : "Merge settings"}
                      </summary>
                      <pre>{JSON.stringify(node.config, null, 2)}</pre>
                    </details>
                  )}
                  {node.type === "ai.analyze" && (
                    <p>{String(node.config.instructions)}</p>
                  )}
                  {node.type === fieldMappingNodeType &&
                    (Array.isArray(node.config.fields) &&
                    node.config.fields.length ? (
                      <ul aria-label="Mapped fields">
                        {node.config.fields.map(
                          (field: unknown, index: number) =>
                            isObject(field) &&
                            typeof field.source === "string" &&
                            typeof field.target === "string" ? (
                              <li key={index}>
                                {field.source} → {field.target}
                              </li>
                            ) : null,
                        )}
                      </ul>
                    ) : (
                      <p>Pass through all fields.</p>
                    ))}
                  {isObject(actionRequirements) &&
                    typeof actionRequirements[node.id] === "string" && (
                      <p>{String(actionRequirements[node.id])}</p>
                    )}
                  {node.type === "connector.operation" && (
                    <p>{String(node.config.operation_id)}</p>
                  )}
                </li>
              ))}
            </ul>
            <p className="field-help">
              Review code for new Actions and Actions with changed requirements.
              Select an approved account for new Connection Nodes before
              publishing.
            </p>
            {proposal?.changes.some((change) => change.kind === "set_policy") &&
              proposal.changes
                .filter((change) => change.kind === "set_policy")
                .map((change) => <p key={change.label}>{change.label}</p>)}
            {!applicable && (
              <p className="field-help">
                Generate again to review a proposal for the current draft.
              </p>
            )}
            <button
              type="button"
              className="button button-small"
              disabled={disabled || busy || !applicable}
              onClick={() => apply.mutate()}
            >
              {unsavedDefinition ? "Use proposal" : "Apply to draft"}
            </button>
          </div>
        )}
      {current && (current.id === applied || current.applied_workflow_id) && (
        <p role="status">
          {unsavedDefinition
            ? "Proposal added to the canvas. Run a preview or save the draft."
            : "Proposal saved to the draft."}
        </p>
      )}
    </details>
  );
}
