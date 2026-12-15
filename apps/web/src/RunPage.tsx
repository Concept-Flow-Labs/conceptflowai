import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  activeRun,
  ApiError,
  errorLocation,
  failureMessage,
  filterCounts,
  filterFailureMessage,
  type FilterCounts,
  mutate,
  reportArtifact,
  reportMetricStep,
  request,
  type Artifact,
  type Run,
  type Step,
  type StepDetail,
  type Workflow,
} from "./api";
import { useWorkspace } from "./App";
import { ErrorNotice, Loading, PageHeading, shortDate, Status } from "./ui";
import { stepPollingInterval } from "./queryPolicy";
import { controlNode, functionWorkflow } from "./functionSchemas";
import { downloadRunResult, resultDownloadFormat } from "./resultDownloads";
import { RunDelivery } from "./RunDelivery";
import { RunConnectorEffects } from "./RunConnectorEffects";
import { actionInputQuery, actionTestPath } from "./actionRunInput";
import { workflowPermissions } from "./workflowLifecycle";
import { RunRecovery } from "./RunRecovery";

export function RunPage() {
  const { runId = "" } = useParams();
  return <RunDetails key={runId} runId={runId} />;
}

function RunDetails({ runId }: { runId: string }) {
  const { session, workspace, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const [downloadError, setDownloadError] = useState<unknown>(null);
  const [downloading, setDownloading] = useState(false);
  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => request<Run>(`/api/v1/runs/${runId}`),
    refetchInterval: (query) =>
      query.state.data && activeRun(query.state.data.value.state)
        ? 1500
        : false,
  });
  const workflow = useQuery({
    queryKey: ["workflow", run.data?.value.workflow_id],
    enabled: !!run.data?.value.workflow_id,
    queryFn: async () =>
      (
        await request<Workflow>(
          `/api/v1/workflows/${run.data?.value.workflow_id}`,
        )
      ).value,
  });
  const definition = run.data?.value.presentation as
    WorkflowDefinition | undefined;
  const parallel = run.data?.value.presentation.execution_profile === "dag.v1";
  const steps = useQuery({
    queryKey: ["run-steps", runId],
    queryFn: async () =>
      (await request<Step[]>(`/api/v1/runs/${runId}/steps`)).value,
    refetchInterval: (query) =>
      stepPollingInterval(
        run.data?.value.state,
        query.state.data,
        query.state.status === "error",
      ),
  });
  const aggregateStep = reportMetricStep(definition, steps.data);
  const filterNode = definition?.nodes.find(
    (node) => node.type === "table.filter",
  );
  const filterStep = steps.data?.find(
    (step) => step.node_id === filterNode?.id,
  );
  const detail = useQuery({
    queryKey: [
      "step-detail",
      runId,
      aggregateStep?.id,
      aggregateStep?.attempts,
      aggregateStep?.state,
    ],
    enabled: !!aggregateStep,
    queryFn: async () =>
      (
        await request<StepDetail>(
          `/api/v1/runs/${runId}/steps/${aggregateStep?.id}`,
        )
      ).value,
  });
  const filterDetail = useQuery({
    queryKey: [
      "step-detail",
      runId,
      filterStep?.id,
      filterStep?.attempts,
      filterStep?.state,
    ],
    enabled: filterStep?.state === "SUCCEEDED",
    queryFn: async () =>
      (
        await request<StepDetail>(
          `/api/v1/runs/${runId}/steps/${filterStep?.id}`,
        )
      ).value,
  });
  const selectedCounts = filterCounts(filterDetail.data?.output);
  const output = run.data ? reportArtifact(run.data.value) : null;
  const resultFormat = resultDownloadFormat(definition?.ui);
  const exportResult = useMutation({
    mutationFn: (format: typeof resultFormat) =>
      downloadRunResult(runId, format),
  });
  const artifact = useQuery({
    queryKey: ["artifact", output],
    enabled: !!output,
    queryFn: async () =>
      (await request<Artifact>(`/api/v1/artifacts/${output}`)).value,
  });
  useEffect(() => {
    if (run.data) setWorkspace(run.data.value.workspace_id);
  }, [run.data, setWorkspace]);
  const cancel = useMutation({
    mutationFn: async () => {
      if (!run.data?.etag)
        throw new Error("Refresh the run status before cancelling.");
      return mutate<Run>(
        `/api/v1/runs/${runId}/cancel`,
        session.csrf_token,
        undefined,
        { token: run.data.etag },
      );
    },
    onSuccess: (result) => {
      client.setQueryData(["run", runId], result);
      void steps.refetch();
    },
  });
  async function download() {
    if (!output) return;
    setDownloadError(null);
    setDownloading(true);
    try {
      const link = (
        await request<{ url: string }>(`/api/v1/artifacts/${output}/download`)
      ).value;
      const url = new URL(link.url);
      if (!["http:", "https:"].includes(url.protocol))
        throw new Error("The download link is unavailable.");
      window.location.assign(url.href);
    } catch (error) {
      setDownloadError(error);
    } finally {
      setDownloading(false);
    }
  }
  if (run.isPending) return <Loading label="Loading run details…" />;
  if (run.error || !run.data)
    return <ErrorNotice error={run.error} onRetry={() => void run.refetch()} />;
  const record = run.data.value;
  const runToken = run.data.etag;
  const isResumedRun = Boolean(record.resumed_from_run_id);
  const hasControlNodes = definition?.nodes.some((node) =>
    controlNode(node.type),
  );
  const permissions = workflowPermissions(workspace.role, workflow.data);
  const canTestAction =
    workspace.id === record.workspace_id && permissions.canEdit;
  const canResume =
    !!record.workflow_id &&
    record.state === "FAILED" &&
    (!parallel || record.error_code === "CONNECTOR_OUTCOME_UNKNOWN") &&
    functionWorkflow(definition) &&
    workspace.id === record.workspace_id &&
    (record.revision ? permissions.canRun : permissions.canEdit);
  const workflowUnavailable =
    !record.workflow_id ||
    (workflow.error instanceof ApiError && workflow.error.status === 404);
  const metricValues = detail.data?.output?.metrics;
  const metrics = Array.isArray(metricValues)
    ? metricValues.filter(
        (item): item is Record<string, unknown> =>
          typeof item === "object" && item !== null && !Array.isArray(item),
      )
    : [];
  const progress =
    steps.data?.filter((step) =>
      ["SUCCEEDED", "SKIPPED", "FAILED"].includes(step.state),
    ).length ?? 0;
  return (
    <>
      <Link
        className="text-link breadcrumb"
        to={
          workflowUnavailable
            ? "/app/workflows"
            : `/app/workflows/${record.workflow_id}`
        }
      >
        {workflowUnavailable ? "Back to workflow library" : "Back to workflow"}
      </Link>
      <PageHeading
        eyebrow={
          record.revision ? `RUN · VERSION ${record.revision}` : "DRAFT PREVIEW"
        }
        title={definition?.name ?? workflow.data?.name ?? "Workflow run"}
        action={<Status state={record.state} />}
      >
        Started {shortDate(record.created_at)} using{" "}
        {record.revision
          ? `published version ${record.revision}`
          : record.workflow_id
            ? "a saved draft"
            : "an unsaved workflow"}
        .
      </PageHeading>
      {record.resumed_from_run_id && (
        <p>
          <Link
            className="text-link"
            to={`/app/runs/${record.resumed_from_run_id}`}
          >
            View the original failed run
          </Link>
        </p>
      )}
      {definition?.nodes.some(
        (node) => node.type === "connector.operation",
      ) && (
        <RunConnectorEffects
          runId={record.id}
          workspaceId={record.workspace_id}
          runState={record.state}
        />
      )}
      {functionWorkflow(definition) &&
        (record.state === "SUCCEEDED" || (parallel && record.outputs)) && (
          <section className="panel">
            <h2>Workflow result</h2>
            {record.state === "SUCCEEDED" &&
              record.outputs &&
              Object.hasOwn(record.outputs, "result") && (
                <div className="button-row">
                  <button
                    className="button"
                    type="button"
                    disabled={exportResult.isPending}
                    onClick={() => exportResult.mutate(resultFormat)}
                  >
                    {resultFormat === "pdf"
                      ? "Download PDF"
                      : resultFormat === "file"
                        ? "Download file"
                        : "Download JSON"}
                  </button>
                  {resultFormat !== "json" && (
                    <button
                      className="button button-secondary"
                      type="button"
                      disabled={exportResult.isPending}
                      onClick={() => exportResult.mutate("json")}
                    >
                      Download JSON
                    </button>
                  )}
                </div>
              )}
            <ErrorNotice error={exportResult.error} />
            <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
              {JSON.stringify(record.outputs, null, 2)}
            </pre>
          </section>
        )}
      <ErrorNotice
        error={cancel.error || steps.error || downloadError}
        onRetry={() => {
          void run.refetch();
          void steps.refetch();
          cancel.reset();
        }}
      />
      <div className="run-layout">
        <div>
          <section className="panel run-overview">
            <div className="run-outcome-icon" aria-hidden="true">
              {record.state === "SUCCEEDED"
                ? "✓"
                : record.state === "FAILED"
                  ? "!"
                  : activeRun(record.state)
                    ? "◷"
                    : "−"}
            </div>
            <div>
              <h2>
                {record.state === "SUCCEEDED"
                  ? "Run completed"
                  : record.state === "FAILED"
                    ? "This run needs attention"
                    : record.state === "CANCELLED"
                      ? "Run cancelled"
                      : record.state === "EXPIRED"
                        ? "This run expired"
                        : record.state === "CANCEL_REQUESTED"
                          ? "Stopping the current step"
                          : record.state === "QUEUED"
                            ? "Run queued"
                            : record.state === "WAITING"
                              ? "Run waiting"
                              : "Workflow running"}
              </h2>
              <p>
                {record.state === "SUCCEEDED"
                  ? "The workflow completed. Your private result is available within its retention period."
                  : record.state === "FAILED"
                    ? "Review the failure below to decide how to recover."
                    : record.state === "CANCELLED"
                      ? "No further steps will start. Previously completed work stays in the history."
                      : record.state === "CANCEL_REQUESTED"
                        ? "Cancellation is in progress. The current attempt is being stopped safely."
                        : record.state === "EXPIRED"
                          ? "The run reached its time limit. Review the workflow before starting again."
                          : `${steps.data ? `${progress} of ${steps.data.length} steps completed.` : "Waiting for step details."} You can keep this page open or return later.`}
              </p>
              {record.error_code && (
                <div className="failure-code">
                  {filterFailureMessage(record.error_code, selectedCounts)}
                  <span className="error-code">{record.error_code}</span>
                </div>
              )}
            </div>
            {output && (
              <button
                className="button"
                type="button"
                onClick={() => void download()}
                disabled={downloading || !!artifact.error}
              >
                {downloading
                  ? "Preparing…"
                  : artifact.data?.media_type === "application/pdf"
                    ? "Download PDF"
                    : "Download result"}
              </button>
            )}
          </section>
          {canResume && runToken && (
            <RunRecovery run={record} token={runToken} />
          )}
          {record.workflow_id &&
            record.state === "SUCCEEDED" &&
            output &&
            artifact.data?.state === "READY" &&
            artifact.data.media_type === "application/pdf" && (
              <RunDelivery run={record} artifactId={output} />
            )}
          {filterStep?.state === "SUCCEEDED" && (
            <FilterResults
              counts={selectedCounts}
              pending={filterDetail.isPending}
              error={filterDetail.error}
              onRetry={() => void filterDetail.refetch()}
            />
          )}
          <section className="panel" aria-labelledby="timeline-heading">
            <div className="section-heading">
              <div>
                <p className="eyebrow">EVERY STEP, VISIBLE</p>
                <h2 id="timeline-heading">Run progress</h2>
              </div>
              {steps.isFetching && (
                <span className="muted small" role="status">
                  Updating…
                </span>
              )}
            </div>
            <ol className="step-list timeline">
              {steps.data?.map((step, index) => {
                const node = definition?.nodes.find(
                  ({ id }) => id === step.node_id,
                );
                const isAction = node?.type === "python.function";
                const waitingFor =
                  parallel && step.state === "PENDING"
                    ? definition?.edges
                        .filter((edge) => edge.to === step.node_id)
                        .map((edge) =>
                          steps.data?.find(
                            (parent) => parent.node_id === edge.from,
                          ),
                        )
                        .filter(
                          (parent) =>
                            parent &&
                            !["SUCCEEDED", "SKIPPED", "FAILED"].includes(
                              parent.state,
                            ),
                        )
                        .map(
                          (parent) =>
                            definition.nodes.find(
                              (item) => item.id === parent?.node_id,
                            )?.label ?? parent?.node_id,
                        )
                        .join(", ")
                    : undefined;
                const reused =
                  isResumedRun &&
                  step.state === "SUCCEEDED" &&
                  step.attempts === 0;
                return (
                  <li
                    className={`step-item timeline-${step.state.toLowerCase()}`}
                    key={step.id}
                  >
                    <span className="step-number" aria-hidden="true">
                      {step.state === "SUCCEEDED" ? "✓" : index + 1}
                    </span>
                    <div>
                      <h3>{node?.label ?? `Step ${step.ordinal + 1}`}</h3>
                      <p>
                        {step.error_code === "UPSTREAM_FAILED"
                          ? "An upstream step failed."
                          : step.error_code
                            ? filterFailureMessage(
                                step.error_code,
                                selectedCounts,
                              )
                            : reused
                              ? "Completed result reused from the source run."
                              : step.state === "SKIPPED"
                                ? parallel
                                  ? "The incoming route or Join rule did not run this step."
                                  : "The condition selected another route."
                                : step.id === filterStep?.id && selectedCounts
                                  ? `${selectedCounts.matched} of ${selectedCounts.input} rows kept; ${selectedCounts.excluded} excluded`
                                  : waitingFor
                                    ? `Waiting for ${waitingFor}`
                                    : parallel && step.state === "READY"
                                      ? "Ready for a worker slot"
                                      : step.attempts
                                        ? `${step.attempts} ${step.attempts === 1 ? "attempt" : "attempts"}`
                                        : "Waiting for the previous step"}
                      </p>
                      {step.error_details && (
                        <p className="danger-text">
                          {errorLocation(step.error_details)}
                        </p>
                      )}
                      {step.state !== "SKIPPED" && (
                        <AttemptHistory
                          runId={runId}
                          step={step}
                          reused={reused}
                          actionWorkflowId={
                            isAction
                              ? (record.workflow_id ?? undefined)
                              : undefined
                          }
                          canTestAction={canTestAction}
                          showOutput={
                            isResumedRun || hasControlNodes || isAction
                          }
                        />
                      )}
                    </div>
                    <Status state={step.state} />
                  </li>
                );
              })}
            </ol>
          </section>
          {aggregateStep && (
            <MetricResults
              metrics={metrics}
              error={detail.error}
              pending={detail.isPending}
              onRetry={() => void detail.refetch()}
            />
          )}
        </div>
        <aside>
          <section className="panel">
            <p className="eyebrow">RUN DETAILS</p>
            <h2>A record you can trace</h2>
            <dl className="detail-list">
              <div>
                <dt>Workflow version</dt>
                <dd>{record.revision || "Draft preview"}</dd>
              </div>
              <div>
                <dt>Accepted</dt>
                <dd>{shortDate(record.created_at)}</dd>
              </div>
              <div>
                <dt>Finished</dt>
                <dd>
                  {record.finished_at
                    ? shortDate(record.finished_at)
                    : "In progress"}
                </dd>
              </div>
              <div>
                <dt>Run reference</dt>
                <dd className="reference">{record.id}</dd>
              </div>
            </dl>
            {activeRun(record.state) && (
              <button
                className="button button-secondary button-wide"
                type="button"
                onClick={() => cancel.mutate()}
                disabled={
                  cancel.isPending || record.state === "CANCEL_REQUESTED"
                }
              >
                {cancel.isPending || record.state === "CANCEL_REQUESTED"
                  ? "Cancelling…"
                  : "Cancel run"}
              </button>
            )}
            {artifact.data && (
              <div className="output-file">
                <strong>{artifact.data.file_name}</strong>
                <p>
                  Private output · expires {shortDate(artifact.data.expires_at)}
                </p>
              </div>
            )}
            <ErrorNotice error={artifact.error} />
            {record.workflow_id && (
              <Link
                className="text-link"
                to={`/app/workflows/${record.workflow_id}`}
              >
                Return to the saved workflow
              </Link>
            )}
          </section>
        </aside>
      </div>
    </>
  );
}

export function FilterResults({
  counts,
  pending,
  error,
  onRetry,
}: {
  counts: FilterCounts | null;
  pending: boolean;
  error: unknown;
  onRetry: () => void;
}) {
  return (
    <section className="panel" aria-labelledby="filter-result-heading">
      <p className="eyebrow">SELECTED ROWS</p>
      <h2 id="filter-result-heading">Filter result</h2>
      <ErrorNotice error={error} onRetry={onRetry} />
      {pending ? (
        <Loading label="Loading filter counts…" />
      ) : !error && counts ? (
        <>
          <dl className="detail-list">
            <div>
              <dt>Input rows</dt>
              <dd>{counts.input.toLocaleString()}</dd>
            </div>
            <div>
              <dt>Rows kept</dt>
              <dd>{counts.matched.toLocaleString()}</dd>
            </div>
            <div>
              <dt>Rows excluded</dt>
              <dd>{counts.excluded.toLocaleString()}</dd>
            </div>
          </dl>
          <p className="field-help">
            {counts.matched === 0
              ? counts.input > 0
                ? "No rows matched. Review the filter before starting a new run; no zero-valued report was invented."
                : "The selected source contains no data rows."
              : "Only retained rows continue to the calculation. No temporal filter was applied."}
          </p>
        </>
      ) : !error ? (
        <p className="field-help">
          Filter counts are unavailable. Refresh the step details.
        </p>
      ) : null}
    </section>
  );
}

function AttemptHistory({
  runId,
  step,
  showOutput,
  actionWorkflowId,
  canTestAction,
  reused,
}: {
  runId: string;
  step: Step;
  showOutput?: boolean;
  actionWorkflowId?: string;
  canTestAction: boolean;
  reused?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const history = useQuery({
    queryKey: ["step-detail", runId, step.id, step.attempts, step.state],
    enabled: open,
    queryFn: async () =>
      (await request<StepDetail>(`/api/v1/runs/${runId}/steps/${step.id}`))
        .value,
    refetchInterval: (query) =>
      open &&
      query.state.data?.history.some((attempt) => attempt.outcome === "RUNNING")
        ? 1500
        : false,
  });
  return (
    <details
      className="attempt-history"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        {reused ? "Reused step output" : `Attempt history (${step.attempts})`}
      </summary>
      {open && (
        <>
          <ErrorNotice
            error={history.error}
            onRetry={() => void history.refetch()}
          />
          {history.isPending ? (
            <Loading label="Loading attempts…" />
          ) : history.data ? (
            <>
              {!reused && <AttemptHistoryContent value={history.data} />}
              {actionWorkflowId &&
                history.data.history.at(-1)?.input_digest && (
                  <ActionAttemptInput
                    workflowId={actionWorkflowId}
                    runId={runId}
                    step={step}
                    canTestAction={canTestAction}
                  />
                )}
              {showOutput && history.data.output && (
                <>
                  <strong>Step output</strong>
                  <pre
                    style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                  >
                    {JSON.stringify(history.data.output, null, 2)}
                  </pre>
                </>
              )}
            </>
          ) : null}
        </>
      )}
    </details>
  );
}

function ActionAttemptInput({
  workflowId,
  runId,
  step,
  canTestAction,
}: {
  workflowId: string;
  runId: string;
  step: Step;
  canTestAction: boolean;
}) {
  const { session } = useWorkspace();
  const [open, setOpen] = useState(false);
  const source = { runId, stepId: step.id, nodeId: step.node_id };
  const captured = useQuery({
    ...actionInputQuery(session.user_id, workflowId, source),
    enabled: open,
  });
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Action input</summary>
      {open && (
        <>
          <ErrorNotice
            error={captured.error}
            onRetry={() => void captured.refetch()}
          />
          {captured.isPending ? (
            <Loading label="Loading Action input…" />
          ) : (
            captured.data !== undefined && (
              <>
                <pre
                  style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
                >
                  {captured.data}
                </pre>
                {canTestAction && (
                  <Link
                    className="text-link"
                    to={actionTestPath(workflowId, source)}
                  >
                    Use input in Action test
                  </Link>
                )}
              </>
            )
          )}
        </>
      )}
    </details>
  );
}

export function AttemptHistoryContent({ value }: { value: StepDetail }) {
  return value.history.length ? (
    <ol>
      {value.history.map((attempt) => (
        <li key={attempt.attempt_number}>
          <strong>
            Attempt {attempt.attempt_number} ·{" "}
            {attempt.outcome.toLowerCase().replaceAll("_", " ")}
          </strong>
          <p>
            Started {shortDate(attempt.started_at)}
            {attempt.finished_at
              ? ` · Finished ${shortDate(attempt.finished_at)}`
              : " · In progress"}
          </p>
          {attempt.error_code && (
            <p>
              {failureMessage(attempt.error_code)}{" "}
              <span className="error-code">{attempt.error_code}</span>
            </p>
          )}
          {attempt.error_details && (
            <p>{errorLocation(attempt.error_details)}</p>
          )}
        </li>
      ))}
    </ol>
  ) : (
    <p className="field-help">No attempt has started yet.</p>
  );
}

export function MetricResults({
  metrics,
  error,
  pending,
  onRetry,
}: {
  metrics: Record<string, unknown>[];
  error: unknown;
  pending: boolean;
  onRetry: () => void;
}) {
  const columns = metrics[0] ? Object.keys(metrics[0]) : [];
  return (
    <section className="panel table-panel">
      <div className="section-heading">
        <div>
          <p className="eyebrow">THE FIGURES</p>
          <h2>Calculated totals</h2>
        </div>
        <span className="muted small">Exact decimal values</span>
      </div>
      <ErrorNotice error={error} onRetry={onRetry} />
      {pending ? (
        <Loading label="Loading calculated totals…" />
      ) : !error && metrics.length > 0 ? (
        <>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  {columns.map((column) => (
                    <th key={column}>{column.replaceAll("_", " ")}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {metrics.slice(0, 20).map((row, index) => (
                  <tr key={index}>
                    {columns.map((column) => (
                      <td key={column}>{String(row[column] ?? "")}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="field-help">
            {metrics.length > 20
              ? `Showing 20 of ${metrics.length} result rows. The report contains the complete supported result.`
              : `${metrics.length} result ${metrics.length === 1 ? "row" : "rows"}. Values are shown without floating-point conversion.`}
          </p>
        </>
      ) : !error ? (
        <p className="muted">This step returned no result rows.</p>
      ) : null}
    </section>
  );
}
