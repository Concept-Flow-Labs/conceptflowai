import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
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
import { planningActive, type PlanningJob } from "./planning";
import { useCommandScope } from "./useCommandScope";
import {
  functionGenerationCommand,
  functionProposalCurrent,
  functionReviewSource,
} from "./functionRuns";
import { ErrorNotice } from "./ui";
import type { useAiSettings } from "./AiSettings";

const reviewPrefix = "review:";
const reviewSourceLimit = 16_384;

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
  onRequirements,
  saveDraft,
  saveReviewDraft,
  prepareUnsaved,
  disabled,
  ai,
  autoGenerate,
  onApplyProposal,
  onBusy,
  onCodeEditing,
  onActivity,
  onAutomaticSettled,
  onShowSettings,
}: {
  node: WorkflowNode;
  workflowId: string;
  draftToken: string;
  saved: boolean;
  requirements: string;
  onRequirements: (requirements: string) => void;
  saveDraft: (requirements: string) => Promise<string>;
  saveReviewDraft: () => Promise<string>;
  prepareUnsaved?: (requirements?: string) => WorkflowDefinition;
  disabled: boolean;
  ai: Pick<
    ReturnType<typeof useAiSettings>,
    "provider" | "model" | "blocker" | "allowExternal"
  >;
  autoGenerate: boolean;
  onApplyProposal: (
    job: Versioned<PlanningJob>,
    source?: WorkflowDefinition,
  ) => Promise<void>;
  onBusy: (id: string, busy: boolean) => void;
  onCodeEditing: (id: string, source: string | null) => void;
  onActivity: (id: string, message: string) => void;
  onAutomaticSettled: (id: string) => void;
  onShowSettings: () => void;
}) {
  const { session, workspace } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const prompt = requirements;
  const [sourceEdit, setSourceEdit] = useState<string | null>(null);
  const storedSource = String(node.config.source ?? "");
  const source = sourceEdit ?? storedSource;
  const edited = source !== storedSource;
  const reviewSizeExceeded =
    edited && new TextEncoder().encode(source).length > reviewSourceLimit;
  const jobKey = `conceptflow.action.${session.user_id}.${workflowId}.${node.id}`;
  const [storedJob, setStoredJob] = useState(() => {
    if (!workflowId) return "";
    try {
      return window.sessionStorage.getItem(jobKey) ?? "";
    } catch {
      return "";
    }
  });
  const reviewing = storedJob.startsWith(reviewPrefix);
  const jobId = reviewing ? storedJob.slice(reviewPrefix.length) : storedJob;
  function showJob(id: string, review = false) {
    const value = review ? reviewPrefix + id : id;
    try {
      if (workflowId) window.sessionStorage.setItem(jobKey, value);
    } catch {
      // Poll the job in memory if session storage is unavailable.
    }
    setStoredJob(value);
  }
  const identity = useRef<CommandIdentity | null>(null);
  const appliedAttempt = useRef("");
  const autoStarted = useRef(false);
  const submittedSource = useRef<string | null>(null);
  const submittedDefinition = useRef<WorkflowDefinition | undefined>(undefined);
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
    mutationFn: async (reviewSource: string | undefined) => {
      const review = reviewSource !== undefined;
      if (disabled || ai.blocker || !ai.provider || !ai.model)
        throw new Error("Configure AI in Settings.");
      if (review) {
        if (
          !reviewSource.trim() ||
          new TextEncoder().encode(reviewSource).length > reviewSourceLimit
        )
          throw new Error("Use Python source within 16 KiB for AI review.");
      } else if (!prompt.trim() || edited) {
        throw new Error(
          "Enter requirements and resolve any unsaved code edits.",
        );
      }
      onActivity(
        node.id,
        review
          ? "Preparing Python code for review."
          : workflowId
            ? "Saving requirements and current draft."
            : "Preparing Action requirements.",
      );
      const isCurrent = capture();
      const local = prepareUnsaved?.(review ? undefined : prompt);
      const token = local
        ? ""
        : review
          ? await saveReviewDraft()
          : await saveDraft(prompt);
      if (!isCurrent())
        throw new Error(
          "Open this Action again to resume work on its function.",
        );
      submittedSource.current = reviewSource ?? null;
      submittedDefinition.current = local;
      const body = functionGenerationCommand({
        nodeId: node.id,
        workflowId,
        draftToken: token,
        unsavedDefinition: local,
        provider: ai.provider.id,
        model: ai.model.id,
        prompt: review ? "Review Python source." : prompt,
        allowExternalProcessing: ai.allowExternal,
        reviewSource,
      });
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify(body),
      );
      const { value } = await mutate<PlanningJob>(
        `/api/v1/workspaces/${workspace.id}/planning/jobs`,
        session.csrf_token,
        body,
        { key: identity.current.key },
      );
      return { value, isCurrent, review };
    },
    onSuccess: ({ value, isCurrent, review }) => {
      if (isCurrent()) {
        identity.current = null;
        showJob(value.id, review);
        onActivity(
          node.id,
          review
            ? "Sent the edited code and its declared schemas for AI review."
            : "Sent requirements and connected schemas to AI.",
        );
      }
    },
    onError: () => {
      onActivity(
        node.id,
        "Could not start the AI request. Review the Action for details.",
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
        !functionProposalCurrent(job.data.value, workflowId ? draftToken : null)
      )
        throw new Error(
          "The draft changed. Start a new request against its current schemas.",
        );
      const updatedWorkflowInputs =
        current?.result?.proposal?.operations.some(
          (operation) => operation.op === "set_input_schema",
        ) === true;
      await onApplyProposal(job.data, submittedDefinition.current);
      return updatedWorkflowInputs;
    },
    onSuccess: (updatedWorkflowInputs) => {
      if (!workflowId) showJob("");
      if (reviewing) {
        setSourceEdit(null);
        onCodeEditing(node.id, null);
        onActivity(
          node.id,
          workflowId
            ? "Saved reviewed Python code to the draft."
            : "Applied reviewed Python code to the Action.",
        );
        return;
      }
      if (updatedWorkflowInputs)
        onActivity(
          node.id,
          "Set up the workflow run form from the inferred input fields.",
        );
      onActivity(
        node.id,
        "Applied the function and its schemas. Review and approve the source before publishing.",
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
  const active =
    !!jobId && (job.isPending || (!!current && planningActive(current.state)));
  const applicable = functionProposalCurrent(
    current,
    workflowId ? draftToken : null,
  );
  const busy = generate.isPending || active || apply.isPending;
  const suggestion =
    reviewing && applicable ? functionReviewSource(current, node.id) : null;
  const codeChangedByAi =
    suggestion !== null && suggestion !== submittedSource.current;
  const ready =
    !disabled &&
    !ai.blocker &&
    !!prompt.trim() &&
    !edited &&
    suggestion === null;
  useEffect(() => {
    onBusy(node.id, busy);
    return () => onBusy(node.id, false);
  }, [busy, node.id, onBusy]);

  const start = generate.mutate;
  useEffect(() => {
    if (autoGenerate && ready && !busy && !autoStarted.current) {
      autoStarted.current = true;
      start(undefined);
    }
  }, [autoGenerate, busy, ready, start]);

  const applyProposal = apply.mutate;
  useEffect(() => {
    if (
      applicable &&
      saved &&
      !disabled &&
      current &&
      (reviewing ? suggestion !== null && !codeChangedByAi : !edited) &&
      appliedAttempt.current !== current.id
    ) {
      appliedAttempt.current = current.id;
      onActivity(
        node.id,
        reviewing
          ? "AI review passed. Applying the validated Python code."
          : "Validated the Python and connected input and output schemas.",
      );
      applyProposal();
    }
  }, [
    applicable,
    applyProposal,
    codeChangedByAi,
    current,
    disabled,
    edited,
    node.id,
    onActivity,
    reviewing,
    saved,
    suggestion,
  ]);

  const state = current?.state;
  const kind = current?.result?.kind;
  const reported = useRef("");
  useEffect(() => {
    if (!state || !current || reported.current === `${current.id}:${state}`)
      return;
    reported.current = `${current.id}:${state}`;
    if (state === "RUNNING") {
      onActivity(
        node.id,
        reviewing ? "Reviewing Python code." : "Generating the function.",
      );
    } else if (
      state === "FAILED" ||
      state === "CANCELLED" ||
      (state === "SUCCEEDED" && kind !== "proposal")
    ) {
      onActivity(
        node.id,
        kind === "clarification"
          ? "Generate this Action again to infer its input and output schemas."
          : state === "CANCELLED"
            ? reviewing
              ? "Code review cancelled."
              : "Generation cancelled."
            : "AI request needs attention. Review the Action for details.",
      );
      onAutomaticSettled(node.id);
    }
  }, [
    current,
    kind,
    node.id,
    onActivity,
    onAutomaticSettled,
    reviewing,
    state,
  ]);

  function editSource(value: string) {
    setSourceEdit(value === storedSource ? null : value);
    onCodeEditing(node.id, value === storedSource ? null : value);
    if (reviewing) showJob("");
    generate.reset();
    apply.reset();
  }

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
        onChange={(event) => onRequirements(event.target.value)}
      />
      <div className="action-node-controls">
        <button
          type="button"
          className="button button-small"
          disabled={!ready || busy}
          onClick={() => generate.mutate(undefined)}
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
          onClick={onShowSettings}
        >
          Schemas, approval & testing
        </button>
      </div>
      <div className="action-python-editor">
        <label htmlFor={`action-source-${node.id}`}>
          {codeChangedByAi ? "Python · AI suggestion" : "Python code"}
        </label>
        <textarea
          id={`action-source-${node.id}`}
          className="mono"
          rows={9}
          value={codeChangedByAi ? (suggestion ?? source) : source}
          readOnly={disabled || busy || codeChangedByAi}
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          wrap="off"
          placeholder="Generate a function or write Python here."
          onChange={(event) => editSource(event.target.value)}
        />
      </div>
      {codeChangedByAi ? (
        <>
          <p role="status">Check the suggested changes before saving.</p>
          <div className="action-node-controls">
            <button
              type="button"
              className="button button-small"
              disabled={disabled || busy || !saved}
              onClick={() => apply.mutate()}
            >
              {workflowId ? "Save reviewed code" : "Use reviewed code"}
            </button>
            <button
              type="button"
              className="button button-small button-secondary"
              disabled={busy}
              onClick={() => {
                showJob("");
                apply.reset();
              }}
            >
              Keep editing
            </button>
          </div>
        </>
      ) : (
        <>
          {edited && (
            <p className="field-help">
              {reviewSizeExceeded
                ? "Use Python code within 16 KiB for AI review."
                : ai.blocker ||
                  (ai.provider?.external_processing
                    ? `Review sends this code and its declared schemas to ${ai.provider.label}.`
                    : "AI reviews this code against its declared schemas before saving.")}
              {!reviewSizeExceeded &&
                !ai.blocker &&
                !saved &&
                " Pending workflow changes are saved before the review starts."}
            </p>
          )}
          <div className="action-node-controls">
            <button
              type="button"
              className="button button-small"
              disabled={
                disabled ||
                busy ||
                !edited ||
                !source.trim() ||
                reviewSizeExceeded ||
                !!ai.blocker
              }
              onClick={() => generate.mutate(source)}
            >
              {busy &&
              (generate.isPending
                ? generate.variables !== undefined
                : reviewing)
                ? "Reviewing code…"
                : workflowId
                  ? "Review & save with AI"
                  : "Review with AI"}
            </button>
            {edited && (
              <button
                type="button"
                className="button button-small button-secondary"
                disabled={busy}
                onClick={() => editSource(storedSource)}
              >
                Discard code edits
              </button>
            )}
          </div>
        </>
      )}
      {reviewing && current?.applied_workflow_id && !edited && (
        <p className="success-text" role="status">
          Reviewed code saved.
        </p>
      )}
      {!reviewing && current?.state === "RUNNING" && (
        <LivePythonPreview source={current.preview_source} />
      )}
      {active && current && (
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={cancel.isPending}
          onClick={() => cancel.mutate()}
        >
          {reviewing ? "Cancel code review" : "Cancel generation"}
        </button>
      )}
      {current?.error_code && (
        <ErrorNotice error={new ApiError(400, current.error_code)} />
      )}
      {kind === "clarification" ? (
        <p role="status">
          Generate again to infer the input and output schemas.
        </p>
      ) : (
        <>
          {current?.result?.summary && <p>{current.result.summary}</p>}
          {current?.result?.blockers.map((blocker, index) => (
            <p key={index} role="alert">
              {blocker}
            </p>
          ))}
        </>
      )}
      {current?.result?.proposal &&
        !current.applied_workflow_id &&
        !applicable && (
          <p className="field-help">
            The draft changed. Start a new request against the current schemas.
          </p>
        )}
      {apply.isError && applicable && !codeChangedByAi && (
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={disabled || busy || !saved}
          onClick={() => apply.mutate()}
        >
          {reviewing ? "Retry saving reviewed code" : "Retry applying function"}
        </button>
      )}
      <ErrorNotice
        error={generate.error || apply.error || cancel.error || job.error}
      />
    </section>
  );
}
