import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  Link,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  workflowArchived,
  workflowMutable,
  workflowLifecycleChanged,
} from "./workflowLifecycle";
import { ArchivedWorkflowNotice } from "./WorkflowLifecycleViews";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  sha256,
  uploadTabular,
  validateFile,
  type Artifact,
  type CommandIdentity,
  type Draft,
  type Workflow,
} from "./api";
import {
  planningActive,
  planningArtifactContext,
  planningAvailable,
  planningResultExpired,
  planningCanApply,
  planningConsentRequired,
  planningContextKey,
  planningQuestionsReady,
  type PlanningApplied,
  type PlanningCreateRequest,
  type PlanningJob,
  type PlanningProvider,
} from "./planning";
import {
  ClarificationForm,
  PlanningConsent,
  PlanningHistory,
  PlanningJobFacts,
  PlanningResultReview,
} from "./PlanningViews";
import { Empty, ErrorNotice, Loading, PageHeading, Status } from "./ui";
import { useCommandScope } from "./useCommandScope";
import { useTabularPreview } from "./useTabularPreview";
import { WorkbookSelector } from "./WorkbookSelector";
import { TABULAR_ACCEPT, type SheetSelection } from "./spreadsheets";
import { workflowHasFilter } from "./graph";

export function PlanningFilterNotice({ workflowId }: { workflowId: string }) {
  return (
    <div className="notice notice-info" role="status">
      <div>
        <strong>Edit this workflow's filters in the graph</strong>
        <p>
          Saved filter values stay outside model context. AI editing is
          unavailable for this filtered draft; use the graphical builder to
          review or change its steps.
        </p>
      </div>
      <Link
        className="button button-secondary"
        to={`/app/workflows/${workflowId}/build`}
      >
        Edit graph
      </Link>
    </div>
  );
}

export function PlanningPage() {
  const { jobId } = useParams();
  const [search] = useSearchParams();
  const { workspace } = useWorkspace();
  const workflowId = search.get("workflow") ?? "";
  return jobId ? (
    <PlanningJobPage key={jobId} jobId={jobId} />
  ) : (
    <PlanningComposer
      key={`${workspace.id}:${workflowId}`}
      workflowId={workflowId}
      initialArtifactId={search.get("artifact")}
    />
  );
}

function PlanningComposer({
  workflowId,
  initialArtifactId,
}: {
  workflowId: string;
  initialArtifactId: string | null;
}) {
  const { workspace, session, capabilities, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const captureCompletion = useCommandScope(workspace.id);
  const [providerId, setProviderId] = useState("");
  const [modelId, setModelId] = useState("");
  const [prompt, setPrompt] = useState("");
  const [consentedContext, setConsentedContext] = useState("");
  const [artifactId, setArtifactId] = useState<string | null>(
    initialArtifactId,
  );
  const [uploading, setUploading] = useState(false);
  const [selection, setSelection] = useState<SheetSelection>({
    sheetName: "",
    headerRow: 1,
  });
  const seededSelection = useRef(false);
  const [uploadError, setUploadError] = useState<unknown>(null);
  const identity = useRef<CommandIdentity | null>(null);
  const uploadIdentity = useRef<CommandIdentity | null>(null);
  const providers = useQuery({
    queryKey: ["planning-providers", workspace.id],
    queryFn: async () =>
      (
        await request<PlanningProvider[]>(
          `/api/v1/planning/providers?workspace_id=${workspace.id}`,
        )
      ).value,
  });
  const workflow = useQuery({
    queryKey: ["workflow", workflowId],
    enabled: !!workflowId,
    queryFn: async () =>
      (await request<Workflow>(`/api/v1/workflows/${workflowId}`)).value,
  });
  const draft = useQuery({
    queryKey: ["draft", workflowId],
    enabled: !!workflowId,
    queryFn: () => request<Draft>(`/api/v1/workflows/${workflowId}/draft`),
  });
  const history = useQuery({
    queryKey: ["planning-history", workspace.id],
    queryFn: async () =>
      (
        await request<PlanningJob[]>(
          `/api/v1/workspaces/${workspace.id}/planning/jobs?limit=50`,
        )
      ).value,
    refetchInterval: (query) =>
      query.state.data?.some((job) => planningActive(job.state)) ? 2000 : false,
  });
  const artifact = useQuery({
    queryKey: ["artifact", artifactId],
    enabled: !!artifactId,
    queryFn: async () =>
      (await request<Artifact>(`/api/v1/artifacts/${artifactId}`)).value,
    refetchInterval: (query) =>
      query.state.data &&
      ["UPLOADING", "SCAN_PENDING", "SCANNING"].includes(query.state.data.state)
        ? 1000
        : false,
  });
  const preview = useTabularPreview(
    artifactId,
    artifact.data?.state === "READY",
    selection,
  );
  useEffect(() => {
    if (
      initialArtifactId &&
      artifactId === initialArtifactId &&
      draft.data &&
      !seededSelection.current
    ) {
      const parser = (
        draft.data.value.definition.nodes as
          { type: string; config: Record<string, unknown> }[] | undefined
      )?.find((node) => node.type === "file.read_xlsx");
      if (
        parser &&
        typeof parser.config.sheet_name === "string" &&
        typeof parser.config.header_row === "number"
      )
        setSelection({
          sheetName: parser.config.sheet_name,
          headerRow: parser.config.header_row,
        });
      seededSelection.current = true;
    }
  }, [draft.data, artifactId, initialArtifactId]);
  useEffect(() => {
    if (workflow.data) setWorkspace(workflow.data.workspace_id);
  }, [workflow.data, setWorkspace]);
  const provider =
    providers.data?.find((item) => item.id === providerId) ??
    providers.data?.[0];
  const model =
    provider?.models.find((item) => item.id === modelId)?.id ??
    provider?.models[0]?.id ??
    "";
  const columns =
    preview.data?.columns.map((column) =>
      typeof column === "string" ? column : column.name,
    ) ?? [];
  const consentScope = planningContextKey({
    provider: provider?.id,
    model,
    prompt,
    workflowId,
    draftEditToken: draft.data?.value.draft_edit_token,
    artifactId,
    columns,
    ...(preview.workbook
      ? { sheetName: selection.sheetName, headerRow: selection.headerRow }
      : {}),
  });
  const consent = consentedContext === consentScope;
  const filteredContext = workflowHasFilter(draft.data?.value.definition);
  const canEdit =
    ["owner", "admin", "builder"].includes(workspace.role) &&
    (!workflowId || workflowMutable(workflow.data));
  const contextReady =
    !filteredContext &&
    (!workflowId ||
      (!!workflow.data && !!draft.data && !workflow.error && !draft.error));
  const fileReady =
    !artifactId ||
    (artifact.data?.state === "READY" && !!preview.data && !preview.error);
  const create = useMutation({
    mutationFn: async () => {
      if (filteredContext)
        throw new ApiError(409, "PLANNING_FILTER_CONTEXT_UNSUPPORTED");
      if (
        !canEdit ||
        !provider ||
        !model ||
        !prompt.trim() ||
        !contextReady ||
        !fileReady ||
        (planningConsentRequired(provider) && !consent)
      )
        throw new Error(
          "Review the request, selected context and processing consent before continuing.",
        );
      const isCurrent = captureCompletion();
      const payload: PlanningCreateRequest = {
        provider: provider.id,
        model,
        prompt,
        workflow_id: workflowId || null,
        draft_edit_token: draft.data?.value.draft_edit_token ?? null,
        ...planningArtifactContext(
          artifactId,
          preview.workbook ? selection : undefined,
        ),
        allow_external_processing: provider.external_processing && consent,
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspace.id, payload]),
      );
      const job = (
        await mutate<PlanningJob>(
          `/api/v1/workspaces/${workspace.id}/planning/jobs`,
          session.csrf_token,
          payload,
          { key: identity.current.key },
        )
      ).value;
      return { job, isCurrent };
    },
    onSuccess: ({ job, isCurrent }) => {
      void client.invalidateQueries({
        queryKey: ["planning-history", job.workspace_id],
      });
      if (isCurrent()) navigate(`/app/plans/${job.id}`);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.code === "PLANNING_DRAFT_CONFLICT")
        void draft.refetch();
      if (workflowLifecycleChanged(error)) void workflow.refetch();
    },
  });
  async function selectFile(file: File | undefined) {
    if (!file) return;
    setArtifactId(null);
    setSelection({ sheetName: "", headerRow: 1 });
    setUploadError(null);
    const problem = validateFile(file, capabilities.limits.upload_max_bytes);
    if (problem) {
      setUploadError(new Error(problem));
      return;
    }
    setUploading(true);
    try {
      const digest = await sha256(file);
      uploadIdentity.current = commandIdentity(
        uploadIdentity.current,
        JSON.stringify([workspace.id, file.name, file.size, digest]),
      );
      const saved = await uploadTabular(
        file,
        workspace.id,
        session.csrf_token,
        digest,
        uploadIdentity.current.key,
      );
      client.setQueryData(["artifact", saved.id], saved);
      setArtifactId(saved.id);
    } catch (error) {
      if (error instanceof ApiError && error.code === "INPUT_EXPIRED")
        uploadIdentity.current = null;
      setUploadError(error);
    } finally {
      setUploading(false);
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }
  const disabled = create.isPending || !canEdit || filteredContext;
  if (providers.isPending && !filteredContext)
    return <Loading label="Loading configured planning models…" />;
  return (
    <>
      <PageHeading
        eyebrow="DESCRIBE YOUR WORKFLOW"
        title={
          workflowId
            ? "Suggest changes to a workflow"
            : "Turn your request into a workflow"
        }
        action={
          <Link
            className="button button-secondary"
            to={workflowId ? `/app/workflows/${workflowId}` : "/app/workflows"}
          >
            {workflowId ? "Back to workflow" : "Workflow library"}
          </Link>
        }
      >
        Explain the outcome you need. Review the proposed steps and changes
        before adding them to a saved draft.
      </PageHeading>
      {workflowArchived(workflow.data) && <ArchivedWorkflowNotice />}
      {filteredContext && <PlanningFilterNotice workflowId={workflowId} />}
      <ErrorNotice
        error={providers.error}
        onRetry={() => void providers.refetch()}
      />
      {!planningAvailable(capabilities) || providers.data?.length === 0 ? (
        <Empty
          title="AI planning is not configured"
          action={
            <Link className="button" to="/app/workflows">
              Open manual workflows
            </Link>
          }
        >
          A model provider must be configured before planning can start. Your
          manual workflows remain available.
        </Empty>
      ) : (
        provider &&
        !filteredContext && (
          <form
            className="planning-form panel"
            onSubmit={submit}
            aria-label="Workflow planning request"
          >
            <h2>
              {workflow.data
                ? `Changes for ${workflow.data.name}`
                : "What would you like to automate?"}
            </h2>
            {workflowId && (
              <>
                <ErrorNotice
                  error={workflow.error || draft.error}
                  onRetry={() => {
                    void workflow.refetch();
                    void draft.refetch();
                  }}
                />
                {!contextReady && !workflow.error && !draft.error && (
                  <p role="status">Loading the saved draft…</p>
                )}
              </>
            )}
            <fieldset disabled={disabled}>
              <legend className="sr-only">Planning request</legend>
              <div className="settings-row">
                <div>
                  <label htmlFor="planning-provider">Model provider</label>
                  <select
                    id="planning-provider"
                    value={provider.id}
                    onChange={(event) => {
                      setProviderId(event.target.value);
                      setModelId("");
                    }}
                  >
                    {providers.data?.map((item) => (
                      <option value={item.id} key={item.id}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="planning-model">Model</label>
                  <select
                    id="planning-model"
                    value={model}
                    onChange={(event) => setModelId(event.target.value)}
                  >
                    {provider.models.map((item) => (
                      <option value={item.id} key={item.id}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
              <label htmlFor="planning-prompt">Describe the outcome</label>
              <textarea
                id="planning-prompt"
                required
                rows={5}
                maxLength={6000}
                value={prompt}
                onChange={(event) => setPrompt(event.target.value)}
                placeholder="For example: Create a PDF showing total revenue by region from my sales CSV."
              />
              <label htmlFor="planning-file">
                Optional CSV or XLSX context
              </label>
              <input
                id="planning-file"
                type="file"
                accept={TABULAR_ACCEPT}
                disabled={uploading || disabled}
                onChange={(event) => {
                  void selectFile(event.target.files?.[0]);
                  event.target.value = "";
                }}
              />
              <p className="field-help">
                A validated file can supply column names for field mapping. Its
                data rows stay outside model context.
              </p>
              {uploading && (
                <p role="status">Uploading the private source file…</p>
              )}
              {artifactId && (
                <div className="file-summary">
                  <div>
                    <strong>
                      {artifact.data?.file_name ?? "Selected source file"}
                    </strong>
                    <p>
                      {artifact.data?.state === "READY"
                        ? "Column context is ready."
                        : artifact.data?.state === "REJECTED"
                          ? "This file did not pass validation."
                          : "Waiting for file validation…"}
                    </p>
                  </div>
                  <button
                    className="button button-small button-secondary"
                    type="button"
                    onClick={() => setArtifactId(null)}
                  >
                    Remove source context
                  </button>
                </div>
              )}
              <ErrorNotice
                error={uploadError || artifact.error || preview.error}
              />
              {preview.workbook && (
                <WorkbookSelector
                  inspection={preview.workbook}
                  value={selection}
                  disabled={disabled || uploading}
                  onChange={setSelection}
                />
              )}
              <PlanningConsent
                provider={provider}
                model={model}
                checked={consent}
                disabled={disabled || uploading || !contextReady || !fileReady}
                onChange={(checked) =>
                  setConsentedContext(checked ? consentScope : "")
                }
                workflowName={workflow.data?.name}
                columns={columns}
                workbookSelection={preview.workbook ? selection : undefined}
              />
              <button
                className="button"
                type="submit"
                disabled={
                  disabled ||
                  !prompt.trim() ||
                  !model ||
                  !contextReady ||
                  !fileReady ||
                  uploading ||
                  (planningConsentRequired(provider) && !consent)
                }
              >
                {create.isPending ? "Starting planning…" : "Prepare a proposal"}
              </button>
            </fieldset>
            <ErrorNotice
              error={create.error}
              onRetry={() => {
                void draft.refetch();
                void providers.refetch();
              }}
            />
          </form>
        )
      )}
      <ErrorNotice
        error={history.error}
        onRetry={() => void history.refetch()}
      />
      {history.data && <PlanningHistory jobs={history.data} />}
    </>
  );
}

function PlanningJobPage({ jobId }: { jobId: string }) {
  const { workspace, session, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const captureCompletion = useCommandScope(workspace.id);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [appliedWorkflow, setAppliedWorkflow] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const clarificationIdentity = useRef<CommandIdentity | null>(null);
  const job = useQuery({
    queryKey: ["planning-job", jobId],
    queryFn: () => request<PlanningJob>(`/api/v1/planning/jobs/${jobId}`),
    refetchInterval: (query) =>
      query.state.data && planningActive(query.state.data.value.state)
        ? 1500
        : false,
  });
  const targetWorkflow = useQuery({
    queryKey: ["workflow", job.data?.value.target_workflow_id],
    enabled: !!job.data?.value.target_workflow_id,
    queryFn: async () =>
      (
        await request<Workflow>(
          `/api/v1/workflows/${job.data!.value.target_workflow_id}`,
        )
      ).value,
  });
  useEffect(() => {
    if (job.data) setWorkspace(job.data.value.workspace_id);
  }, [job.data, setWorkspace]);
  useEffect(() => {
    if (job.data?.value.applied_workflow_id) setStale(false);
  }, [job.data?.value.applied_workflow_id]);
  const cancel = useMutation({
    mutationFn: async () => {
      if (!job.data?.etag)
        throw new Error("Refresh the request before cancelling.");
      return mutate<PlanningJob>(
        `/api/v1/planning/jobs/${jobId}/cancel`,
        session.csrf_token,
        undefined,
        { token: job.data.etag },
      );
    },
    onSuccess: (result) => {
      client.setQueryData(["planning-job", jobId], result);
      void client.invalidateQueries({ queryKey: ["planning-history"] });
    },
  });
  const clarify = useMutation({
    onError: (error) => {
      if (workflowLifecycleChanged(error)) void targetWorkflow.refetch();
    },
    mutationFn: async () => {
      if (
        job.data?.value.target_workflow_id &&
        !workflowMutable(targetWorkflow.data)
      )
        throw new ApiError(409, "WORKFLOW_ARCHIVED");
      const questions = job.data?.value.result?.questions ?? [];
      if (!planningQuestionsReady(questions, answers))
        throw new Error("Answer the required questions before continuing.");
      const isCurrent = captureCompletion();
      const payload = {
        answers: questions
          .filter((question) => !!answers[question.id]?.trim())
          .map((question) => ({
            question_id: question.id,
            value: answers[question.id],
          })),
      };
      clarificationIdentity.current = commandIdentity(
        clarificationIdentity.current,
        JSON.stringify([jobId, payload]),
      );
      const next = (
        await mutate<PlanningJob>(
          `/api/v1/planning/jobs/${jobId}/clarify`,
          session.csrf_token,
          payload,
          { key: clarificationIdentity.current.key },
        )
      ).value;
      return { next, isCurrent };
    },
    onSuccess: ({ next, isCurrent }) => {
      void client.invalidateQueries({
        queryKey: ["planning-history", next.workspace_id],
      });
      if (isCurrent()) navigate(`/app/plans/${next.id}`);
    },
  });
  const apply = useMutation({
    mutationFn: () => {
      if (
        job.data?.value.target_workflow_id &&
        !workflowMutable(targetWorkflow.data)
      )
        throw new ApiError(409, "WORKFLOW_ARCHIVED");
      if (
        !job.data?.etag ||
        !planningCanApply(job.data.value) ||
        !job.data.value.result_hash
      )
        throw new Error("This proposal is not ready to apply.");
      return mutate<PlanningApplied>(
        `/api/v1/planning/jobs/${jobId}/apply`,
        session.csrf_token,
        { result_hash: job.data.value.result_hash },
        { token: job.data.etag },
      );
    },
    onSuccess: (result) => {
      setAppliedWorkflow(result.value.workflow.id);
      client.setQueryData(["draft", result.value.workflow.id], {
        value: result.value.draft,
        etag: `"${result.value.draft.draft_edit_token}"`,
      });
      void Promise.all([
        client.invalidateQueries({ queryKey: ["library"] }),
        client.invalidateQueries({
          queryKey: ["workflow", result.value.workflow.id],
        }),
        client.invalidateQueries({ queryKey: ["planning-job", jobId] }),
        client.invalidateQueries({ queryKey: ["planning-history"] }),
      ]);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setStale(true);
        void job.refetch();
        void targetWorkflow.refetch();
      }
    },
  });
  if (job.isPending) return <Loading label="Loading your planning request…" />;
  if (job.error || !job.data)
    return <ErrorNotice error={job.error} onRetry={() => void job.refetch()} />;
  const value = job.data.value;
  const result = value.result;
  const active = planningActive(value.state);
  const canEdit = ["owner", "admin", "builder"].includes(workspace.role);
  const targetCanEdit =
    !value.target_workflow_id || workflowMutable(targetWorkflow.data);
  const busy = cancel.isPending || clarify.isPending || apply.isPending;
  return (
    <>
      <Link className="text-link breadcrumb" to="/app/plans">
        All planning requests
      </Link>
      <PageHeading
        eyebrow="WORKFLOW PLANNING"
        title={
          result?.kind === "proposal"
            ? "Review your workflow proposal"
            : "Your planning request"
        }
        action={<Status state={value.state} />}
      >
        Prepared with {value.provider} using {value.model}. Review the result
        before applying any change.
      </PageHeading>
      {workflowArchived(targetWorkflow.data) && <ArchivedWorkflowNotice />}
      <ErrorNotice
        error={
          cancel.error || clarify.error || apply.error || targetWorkflow.error
        }
        onRetry={() => void job.refetch()}
      />
      {active && (
        <section className="panel" aria-live="polite">
          <h2>
            {value.state === "QUEUED"
              ? "Waiting for the planning worker"
              : "Preparing your proposal"}
          </h2>
          <p>
            Your request is saved. You can return later to review the result.
          </p>
          <button
            className="button button-secondary"
            type="button"
            disabled={!canEdit || busy}
            onClick={() => cancel.mutate()}
          >
            {cancel.isPending ? "Cancelling…" : "Cancel planning"}
          </button>
          <p className="field-help">
            An in-flight provider request may still complete after cancellation.
          </p>
        </section>
      )}
      {value.state === "FAILED" && (
        <ErrorNotice
          error={new ApiError(400, value.error_code ?? "PLANNING_FAILED")}
        />
      )}
      {value.state === "CANCELLED" && (
        <section className="panel">
          <h2>Planning was cancelled</h2>
          <p>No proposal was applied to a workflow.</p>
          <Link
            className="button button-secondary"
            to={
              value.target_workflow_id
                ? `/app/plans?workflow=${value.target_workflow_id}`
                : "/app/plans"
            }
          >
            Start a new request
          </Link>
        </section>
      )}
      {stale && (
        <div className="notice notice-warning" role="alert">
          <div>
            <strong>The workflow or proposal changed.</strong>
            <p>
              Regenerate against the latest saved draft before applying changes.
              Your existing workflow remains saved.
            </p>
          </div>
          <Link
            className="button button-secondary"
            to={
              value.target_workflow_id
                ? `/app/plans?workflow=${value.target_workflow_id}`
                : "/app/plans"
            }
          >
            Start a request from the latest draft
          </Link>
        </div>
      )}
      {value.state === "SUCCEEDED" && !result && (
        <section className="panel">
          <h2>
            {planningResultExpired(value)
              ? "This proposal review has expired"
              : "No retained proposal is available"}
          </h2>
          <p>
            Start a new planning request to prepare a fresh review against the
            current workflow.
          </p>
          <Link
            className="button button-secondary"
            to={
              value.target_workflow_id
                ? `/app/plans?workflow=${value.target_workflow_id}`
                : "/app/plans"
            }
          >
            Prepare a new request
          </Link>
        </section>
      )}
      {result && (
        <PlanningResultReview
          result={result}
          appliedWorkflowId={appliedWorkflow ?? value.applied_workflow_id}
          canApply={
            canEdit &&
            targetCanEdit &&
            !stale &&
            !busy &&
            planningCanApply(value)
          }
          pending={apply.isPending}
          onApply={() => apply.mutate()}
        />
      )}
      {value.state === "SUCCEEDED" && result?.kind === "clarification" && (
        <section className="panel">
          <ClarificationForm
            questions={result.questions}
            answers={answers}
            disabled={busy || !canEdit || !targetCanEdit}
            ready={planningQuestionsReady(result.questions, answers)}
            onChange={(id, text) => setAnswers({ ...answers, [id]: text })}
            onSubmit={(event) => {
              event.preventDefault();
              clarify.mutate();
            }}
            provider={value.provider}
            model={value.model}
          />
          <ErrorNotice error={clarify.error} />
        </section>
      )}
      <PlanningJobFacts job={value} />
    </>
  );
}
