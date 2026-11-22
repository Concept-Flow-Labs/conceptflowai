import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { commandIdentity, mutate, request, type CommandIdentity } from "./api";
import type { WorkflowNode } from "./graph";

import { isObject } from "./functionSchemas";
import {
  planningActive,
  planningCanApply,
  planningQuestionsReady,
  type PlanningJob,
  type PlanningProvider,
} from "./planning";
import { ClarificationForm } from "./PlanningViews";
import { useCommandScope } from "./useCommandScope";
import { functionGenerationCommand } from "./functionRuns";
import { ErrorNotice, Status } from "./ui";

function selectedOrOnly<T extends { id: string }>(
  options: readonly T[],
  selected: string,
) {
  return options.length === 1
    ? options[0]
    : options.find((option) => option.id === selected);
}

export function LivePythonPreview({ source }: { source?: string | null }) {
  const box = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [source]);
  return source ? (
    <pre
      className="generation-source"
      ref={box}
      aria-label="Live Python preview"
      tabIndex={0}
    >
      {source}
    </pre>
  ) : (
    <p role="status">Waiting for source from the model…</p>
  );
}

export function FunctionGeneration({
  node,
  workflowId,
  draftToken,
  saved,
  saveDraft,
  disabled,
  onGeneratedApply,
}: {
  node: WorkflowNode;
  workflowId: string;
  draftToken: string;
  saved: boolean;
  saveDraft?: () => Promise<string>;
  disabled: boolean;
  onGeneratedApply: () => Promise<void>;
}) {
  const { session, workspace, capabilities } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const [prompt, setPrompt] = useState("");
  const [selection, setSelection] = useState({ provider: "", model: "" });
  const [consent, setConsent] = useState("");
  const [jobId, setJobId] = useState("");
  const panelRef = useRef<HTMLElement>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const clarificationIdentity = useRef<CommandIdentity | null>(null);
  const identity = useRef<CommandIdentity | null>(null);
  const providers = useQuery({
    queryKey: ["planning-providers", workspace.id],
    enabled: capabilities.features.ai_planning,
    queryFn: async () =>
      (
        await request<PlanningProvider[]>(
          `/api/v1/planning/providers?workspace_id=${workspace.id}`,
        )
      ).value,
  });
  const availableProviders =
    (capabilities.features.ai_planning && providers.data) || [];
  const provider = selectedOrOnly(availableProviders, selection.provider);
  const models = provider?.models ?? [];
  const model = selectedOrOnly(
    models,
    selection.provider === provider?.id ? selection.model : "",
  );
  const contextKey = JSON.stringify([
    workflowId,
    node.id,
    draftToken,
    prompt,
    provider?.id,
    model?.id,
    node.config.input_schema,
    node.config.output_schema,
  ]);
  const job = useQuery({
    queryKey: ["python-generation", jobId],
    enabled: !!jobId,
    queryFn: () => request<PlanningJob>(`/api/v1/planning/jobs/${jobId}`),
    refetchInterval: (query) =>
      query.state.data && planningActive(query.state.data.value.state)
        ? 500
        : false,
  });
  const displayedJobId = job.data?.value.id;
  useEffect(() => {
    if (displayedJobId && panelRef.current) panelRef.current.scrollTop = 0;
  }, [displayedJobId]);
  const generate = useMutation({
    mutationFn: async () => {
      if ((!saved && !saveDraft) || !provider || !model || !prompt.trim())
        throw new Error(
          "Save this function and choose a model before generation.",
        );
      if (provider.external_processing && consent !== contextKey)
        throw new Error(
          "Review the exact generation context and allow external processing.",
        );
      const isCurrent = capture();
      const token = saveDraft ? await saveDraft() : draftToken;
      if (!isCurrent())
        throw new Error("Open this function again to generate source.");
      const body = functionGenerationCommand({
        nodeId: node.id,
        workflowId,
        draftToken: token,
        provider: provider.id,
        model: model.id,
        prompt,
        allowExternalProcessing:
          provider.external_processing && consent === contextKey,
      });
      identity.current = commandIdentity(
        jobId && job.data && !planningActive(job.data.value.state)
          ? null
          : identity.current,
        JSON.stringify(body),
      );
      const value = (
        await mutate<PlanningJob>(
          `/api/v1/workspaces/${workspace.id}/planning/jobs`,
          session.csrf_token,
          body,
          { key: identity.current.key },
        )
      ).value;
      return { value, isCurrent };
    },
    onSuccess: ({ value, isCurrent }) => {
      if (isCurrent()) setJobId(value.id);
    },
  });
  const apply = useMutation({
    mutationFn: async () => {
      const current = job.data;
      if (!saved || !current || !planningCanApply(current.value))
        throw new Error(
          "Review a current successful proposal before applying.",
        );
      await mutate(
        `/api/v1/planning/jobs/${current.value.id}/apply`,
        session.csrf_token,
        { result_hash: current.value.result_hash },
        { token: current.etag ?? `"${current.value.state_version}"` },
      );
      await job.refetch();
      await onGeneratedApply();
    },
  });
  const cancel = useMutation({
    mutationFn: async () => {
      const current = job.data;
      if (!current || !planningActive(current.value.state)) return;
      await mutate(
        `/api/v1/planning/jobs/${current.value.id}/cancel`,
        session.csrf_token,
        undefined,
        { token: current.etag ?? `"${current.value.state_version}"` },
      );
      await job.refetch();
    },
  });
  const clarify = useMutation({
    mutationFn: async () => {
      const questions = job.data?.value.result?.questions ?? [];
      if (!saved || !planningQuestionsReady(questions, answers))
        throw new Error(
          "Save the current function and answer the required questions before continuing.",
        );
      const isCurrent = capture();
      const body = {
        answers: questions
          .filter((question) => !!answers[question.id]?.trim())
          .map((question) => ({
            question_id: question.id,
            value: answers[question.id],
          })),
      };
      clarificationIdentity.current = commandIdentity(
        clarificationIdentity.current,
        JSON.stringify([jobId, body]),
      );
      const next = (
        await mutate<PlanningJob>(
          `/api/v1/planning/jobs/${jobId}/clarify`,
          session.csrf_token,
          body,
          { key: clarificationIdentity.current.key },
        )
      ).value;
      return { next, isCurrent };
    },
    onSuccess: ({ next, isCurrent }) => {
      if (isCurrent()) {
        setJobId(next.id);
        setAnswers({});
      }
    },
  });
  const proposed = job.data?.value.result?.proposal?.definition;
  const proposedNode =
    isObject(proposed) && Array.isArray(proposed.nodes)
      ? (proposed.nodes.find(
          (item: unknown) => isObject(item) && item.id === node.id,
        ) as Record<string, unknown> | undefined)
      : undefined;
  const proposedSource =
    proposedNode &&
    isObject(proposedNode.config) &&
    typeof proposedNode.config.source === "string"
      ? proposedNode.config.source
      : null;
  return (
    <section aria-label="Generate function" ref={panelRef}>
      {job.data && (
        <>
          <Status state={job.data.value.state} />
          {job.data.value.state === "RUNNING" && (
            <LivePythonPreview source={job.data.value.preview_source} />
          )}
          {planningActive(job.data.value.state) && (
            <button
              type="button"
              className="button button-small button-secondary"
              disabled={disabled || cancel.isPending}
              onClick={() => cancel.mutate()}
            >
              Cancel generation
            </button>
          )}
          {job.data.value.error_code && (
            <p role="alert">
              Generation could not complete: {job.data.value.error_code}. Review
              configuration or usage before starting another job.
            </p>
          )}
          <p>{job.data.value.result?.summary}</p>
          {job.data.value.result?.kind === "clarification" && (
            <ClarificationForm
              questions={job.data.value.result.questions}
              answers={answers}
              disabled={disabled || !saved || clarify.isPending}
              ready={planningQuestionsReady(
                job.data.value.result.questions,
                answers,
              )}
              onChange={(id, value) => setAnswers({ ...answers, [id]: value })}
              onSubmit={(event) => {
                event.preventDefault();
                clarify.mutate();
              }}
              provider={job.data.value.provider}
              model={job.data.value.model}
            />
          )}
          {job.data.value.result?.blockers.map((blocker, index) => (
            <p key={index} role="alert">
              {blocker}
            </p>
          ))}
          {proposedSource !== null && (
            <>
              <label htmlFor={`proposed-source-${node.id}`}>
                Proposed source (not approved)
              </label>
              <textarea
                id={`proposed-source-${node.id}`}
                className="mono generation-source"
                rows={10}
                readOnly
                value={proposedSource}
              />
              {isObject(proposedNode?.config) && (
                <details open>
                  <summary>Proposed input and output schemas</summary>
                  <strong>Input schema</strong>
                  <pre>
                    {JSON.stringify(proposedNode.config.input_schema, null, 2)}
                  </pre>
                  <strong>Output schema</strong>
                  <pre>
                    {JSON.stringify(proposedNode.config.output_schema, null, 2)}
                  </pre>
                  {job.data.value.result?.proposal?.operations.some(
                    (operation) => operation.op === "set_input_schema",
                  ) && (
                    <p>
                      The proposed input schema also sets the workflow’s manual
                      inputs.
                    </p>
                  )}
                </details>
              )}
              <button
                type="button"
                className="button button-secondary"
                disabled={
                  disabled ||
                  !saved ||
                  !planningCanApply(job.data.value) ||
                  apply.isPending
                }
                onClick={() => apply.mutate()}
              >
                Apply function proposal to saved draft
              </button>
            </>
          )}
        </>
      )}
      <label htmlFor={`function-prompt-${node.id}`}>
        What should this function do?
      </label>
      <textarea
        id={`function-prompt-${node.id}`}
        value={prompt}
        rows={3}
        maxLength={6000}
        disabled={disabled}
        onChange={(event) => setPrompt(event.target.value)}
      />
      {!saved && !saveDraft && (
        <p className="field-help">
          Apply or revert pending step settings and resolve any draft errors to
          generate code.
        </p>
      )}
      <label>
        Provider
        <select
          disabled={disabled || !availableProviders.length}
          value={provider?.id ?? ""}
          onChange={(event) => {
            setSelection({ provider: event.target.value, model: "" });
            setConsent("");
          }}
        >
          {availableProviders.length !== 1 && (
            <option value="">
              {availableProviders.length
                ? "Choose configured provider"
                : providers.isFetching
                  ? "Loading providers…"
                  : "No available provider"}
            </option>
          )}
          {availableProviders.map((value) => (
            <option key={value.id} value={value.id}>
              {value.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Model
        <select
          disabled={disabled || !models.length}
          value={model?.id ?? ""}
          onChange={(event) => {
            if (!provider) return;
            setSelection({
              provider: provider.id,
              model: event.target.value,
            });
            setConsent("");
          }}
        >
          {models.length !== 1 && <option value="">Choose model</option>}
          {models.map((value) => (
            <option key={value.id} value={value.id}>
              {value.label}
            </option>
          ))}
        </select>
      </label>
      <p className="field-help">
        Only this description and the function’s displayed schemas are sent. AI
        proposes the Python source and both schemas from your instructions.
        Review them before applying.
      </p>
      {(saved || saveDraft) && (
        <details>
          <summary>Review function schemas</summary>
          <strong>Input schema</strong>
          <pre>{JSON.stringify(node.config.input_schema, null, 2)}</pre>
          <strong>Output schema</strong>
          <pre>{JSON.stringify(node.config.output_schema, null, 2)}</pre>
        </details>
      )}
      {provider?.external_processing && (
        <label>
          <input
            type="checkbox"
            checked={consent === contextKey}
            disabled={disabled}
            onChange={(event) =>
              setConsent(event.target.checked ? contextKey : "")
            }
          />
          Allow this provider to process the displayed description and function
          schemas.
        </label>
      )}
      <button
        type="button"
        className="button button-secondary"
        disabled={
          disabled ||
          (!saved && !saveDraft) ||
          !provider ||
          !model ||
          !prompt.trim() ||
          generate.isPending ||
          (!!jobId &&
            (job.isPending ||
              (!!job.data && planningActive(job.data.value.state)))) ||
          (provider.external_processing && consent !== contextKey)
        }
        onClick={() => generate.mutate()}
      >
        {saveDraft
          ? "Save draft and generate source"
          : "Generate source proposal"}
      </button>
      <button
        type="button"
        className="button button-small button-secondary"
        disabled={
          disabled ||
          generate.isPending ||
          !(selection.provider || selection.model || consent)
        }
        onClick={() => {
          setSelection({ provider: "", model: "" });
          setConsent("");
        }}
      >
        Reset AI options
      </button>
      {!capabilities.features.ai_planning && (
        <p className="field-help">
          Configure an AI provider and restart the app to generate a function.
          You can also write and review source directly.
        </p>
      )}
      {capabilities.features.ai_planning &&
        providers.isSuccess &&
        !availableProviders.length && (
          <p className="field-help">
            No AI provider is available to this workspace. Check the workspace’s
            provider policy.
          </p>
        )}
      <ErrorNotice
        error={
          providers.error ||
          generate.error ||
          job.error ||
          apply.error ||
          cancel.error ||
          clarify.error
        }
      />
    </section>
  );
}
