import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type Versioned,
} from "./api";
import type { WorkflowNode } from "./graph";
import {
  planningActive,
  planningQuestionsReady,
  type PlanningJob,
} from "./planning";
import { ClarificationForm } from "./PlanningViews";
import { useCommandScope } from "./useCommandScope";
import {
  functionGenerationCommand,
  functionProposalCurrent,
} from "./functionRuns";
import { ErrorNotice } from "./ui";
import type { useAiSettings } from "./AiSettings";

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
  requirements,
  saveDraft,
  disabled,
  ai,
  autoGenerate,
  onApplyProposal,
  onBusy,
  onActivity,
  onAutomaticSettled,
  onShowSource,
}: {
  node: WorkflowNode;
  workflowId: string;
  draftToken: string;
  saved: boolean;
  requirements: string;
  saveDraft: (requirements: string) => Promise<string>;
  disabled: boolean;
  ai: Pick<
    ReturnType<typeof useAiSettings>,
    "provider" | "model" | "blocker" | "allowExternal"
  >;
  autoGenerate: boolean;
  onApplyProposal: (job: Versioned<PlanningJob>) => Promise<void>;
  onBusy: (id: string, busy: boolean) => void;
  onActivity: (id: string, message: string) => void;
  onAutomaticSettled: (id: string) => void;
  onShowSource: () => void;
}) {
  const { session, workspace } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const [prompt, setPrompt] = useState(requirements);
  const jobKey = `conceptflow.action.${session.user_id}.${workflowId}.${node.id}`;
  const [jobId, setJobId] = useState(() => {
    try {
      return window.sessionStorage.getItem(jobKey) ?? "";
    } catch {
      return "";
    }
  });
  function showJob(id: string) {
    try {
      window.sessionStorage.setItem(jobKey, id);
    } catch {
      // Poll the job in memory if session storage is unavailable.
    }
    setJobId(id);
  }
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const clarificationIdentity = useRef<CommandIdentity | null>(null);
  const identity = useRef<CommandIdentity | null>(null);
  const appliedAttempt = useRef("");
  const autoStarted = useRef(false);
  const job = useQuery({
    queryKey: ["python-generation", jobId],
    enabled: !!jobId,
    queryFn: () => request<PlanningJob>(`/api/v1/planning/jobs/${jobId}`),
    refetchInterval: (query) =>
      query.state.data && planningActive(query.state.data.value.state)
        ? 500
        : false,
  });
  const current = job.data?.value;
  const generate = useMutation({
    mutationFn: async () => {
      if (disabled || ai.blocker || !ai.provider || !ai.model || !prompt.trim())
        throw new Error("Enter requirements and configure AI in Settings.");
      onActivity(node.id, "Saving requirements and current draft.");
      const isCurrent = capture();
      const token = await saveDraft(prompt);
      if (!isCurrent())
        throw new Error("Open this Action again to generate its function.");
      const body = functionGenerationCommand({
        nodeId: node.id,
        workflowId,
        draftToken: token,
        provider: ai.provider.id,
        model: ai.model.id,
        prompt,
        allowExternalProcessing: ai.allowExternal,
      });
      identity.current = commandIdentity(
        current && !planningActive(current.state) ? null : identity.current,
        JSON.stringify(body),
      );
      const { value } = await mutate<PlanningJob>(
        `/api/v1/workspaces/${workspace.id}/planning/jobs`,
        session.csrf_token,
        body,
        { key: identity.current.key },
      );
      return { value, isCurrent };
    },
    onSuccess: ({ value, isCurrent }) => {
      if (isCurrent()) {
        setAnswers({});
        showJob(value.id);
        onActivity(node.id, "Sent requirements and connected schemas to AI.");
      }
    },
    onError: () => {
      onActivity(
        node.id,
        "Could not start generation. Review the Action for details.",
      );
      onAutomaticSettled(node.id);
    },
  });
  const apply = useMutation({
    mutationFn: async () => {
      if (
        disabled ||
        !saved ||
        !job.data ||
        !functionProposalCurrent(job.data.value, draftToken)
      )
        throw new Error(
          "The draft has changed. Generate again against its current schemas.",
        );
      const updatedWorkflowInputs =
        current?.result?.proposal?.operations.some(
          (operation) => operation.op === "set_input_schema",
        ) === true;
      await onApplyProposal(job.data);
      return updatedWorkflowInputs;
    },
    onSuccess: (updatedWorkflowInputs) => {
      if (updatedWorkflowInputs)
        onActivity(
          node.id,
          "Set up the workflow run form from the inferred input fields.",
        );
      onActivity(
        node.id,
        "Applied the function and its schemas to the draft. Review the source before publishing.",
      );
      onAutomaticSettled(node.id);
    },
    onError: () => {
      onActivity(
        node.id,
        "Could not apply the proposal. Review the Action for details.",
      );
      onAutomaticSettled(node.id);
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
  const questions = current?.result?.questions ?? [];
  const clarify = useMutation({
    mutationFn: async () => {
      if (!saved || !planningQuestionsReady(questions, answers))
        throw new Error(
          "Save the draft and answer the required questions before continuing.",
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
      const { value } = await mutate<PlanningJob>(
        `/api/v1/planning/jobs/${jobId}/clarify`,
        session.csrf_token,
        body,
        { key: clarificationIdentity.current.key },
      );
      return { value, isCurrent };
    },
    onSuccess: ({ value, isCurrent }) => {
      if (isCurrent()) {
        showJob(value.id);
        setAnswers({});
        onActivity(node.id, "Sent clarification and resumed generation.");
      }
    },
  });
  const active =
    !!jobId && (job.isPending || (!!current && planningActive(current.state)));
  const applicable = functionProposalCurrent(current, draftToken);
  const busy =
    generate.isPending || active || clarify.isPending || apply.isPending;
  const ready = !disabled && !ai.blocker && !!prompt.trim();
  useEffect(() => {
    onBusy(node.id, busy);
    return () => onBusy(node.id, false);
  }, [busy, node.id, onBusy]);

  const start = generate.mutate;
  useEffect(() => {
    if (autoGenerate && ready && !busy && !autoStarted.current) {
      autoStarted.current = true;
      start();
    }
  }, [autoGenerate, busy, ready, start]);

  const applyProposal = apply.mutate;
  useEffect(() => {
    if (
      applicable &&
      saved &&
      !disabled &&
      current &&
      appliedAttempt.current !== current.id
    ) {
      appliedAttempt.current = current.id;
      onActivity(
        node.id,
        "Validated the Python and connected input and output schemas.",
      );
      applyProposal();
    }
  }, [
    applicable,
    applyProposal,
    current,
    disabled,
    node.id,
    onActivity,
    saved,
  ]);

  const state = current?.state;
  const kind = current?.result?.kind;
  const reported = useRef("");
  useEffect(() => {
    if (!state || !current || reported.current === `${current.id}:${state}`)
      return;
    reported.current = `${current.id}:${state}`;
    if (state === "RUNNING") {
      onActivity(node.id, "Generating the function.");
    } else if (
      state === "FAILED" ||
      state === "CANCELLED" ||
      (state === "SUCCEEDED" && kind !== "proposal")
    ) {
      onActivity(
        node.id,
        kind === "clarification"
          ? "AI needs clarification to finish this Action."
          : state === "CANCELLED"
            ? "Generation cancelled."
            : "Generation needs attention. Review the Action for details.",
      );
      onAutomaticSettled(node.id);
    }
  }, [current, kind, node.id, onActivity, onAutomaticSettled, state]);

  return (
    <section aria-label={`${node.label} requirements`}>
      <label htmlFor={`function-prompt-${node.id}`}>Requirements</label>
      <textarea
        id={`function-prompt-${node.id}`}
        rows={3}
        maxLength={6000}
        value={prompt}
        placeholder="What should this Action do?"
        disabled={disabled || busy}
        onChange={(event) => setPrompt(event.target.value)}
      />
      <div className="action-node-controls">
        <button
          type="button"
          className="button button-small"
          disabled={!ready || busy}
          onClick={() => generate.mutate()}
        >
          {busy
            ? "Working…"
            : node.config.source
              ? "Regenerate function"
              : "Generate function"}
        </button>
        <button
          type="button"
          className="button button-small button-secondary"
          onClick={onShowSource}
        >
          View or edit code
        </button>
      </div>
      {current?.state === "RUNNING" && (
        <LivePythonPreview source={current.preview_source} />
      )}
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
      {current?.error_code && (
        <ErrorNotice error={new ApiError(400, current.error_code)} />
      )}
      {current?.result?.summary && <p>{current.result.summary}</p>}
      {current?.result?.blockers.map((blocker, index) => (
        <p key={index} role="alert">
          {blocker}
        </p>
      ))}
      {kind === "clarification" && current && (
        <ClarificationForm
          questions={questions}
          answers={answers}
          disabled={disabled || !saved || clarify.isPending}
          ready={planningQuestionsReady(questions, answers)}
          onChange={(id, value) => setAnswers({ ...answers, [id]: value })}
          onSubmit={(event) => {
            event.preventDefault();
            clarify.mutate();
          }}
          provider={current.provider}
          model={current.model}
        />
      )}
      {current?.result?.proposal &&
        !current.applied_workflow_id &&
        !applicable && (
          <p className="field-help">
            The draft changed. Generate again against the current schemas.
          </p>
        )}
      {apply.isError && applicable && (
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={disabled || busy || !saved}
          onClick={() => apply.mutate()}
        >
          Retry applying function
        </button>
      )}
      <ErrorNotice
        error={
          generate.error ||
          apply.error ||
          clarify.error ||
          cancel.error ||
          job.error
        }
      />
    </section>
  );
}
