import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  activeRun,
  ApiError,
  commandIdentity,
  draftPatch,
  mutate,
  parseValidation,
  request,
  reportInputReadiness,
  reportExecutionAvailable,
  sha256,
  uploadTabular,
  validateFile,
  type Artifact,
  type Draft,
  type Revision,
  type Run,
  type RunSummary,
  type CommandIdentity,
} from "./api";
import { useWorkspace } from "./App";
import {
  bytes,
  ErrorNotice,
  Loading,
  PageHeading,
  shortDate,
  Status,
  WorkflowBack,
} from "./ui";
import { runHistoryKey } from "./queryPolicy";
import { useCommandScope } from "./useCommandScope";
import { PublishedExecutionNotice, ReportSettings } from "./ReportSettings";
import { planningAvailable } from "./planning";
import { hasFileSteps, orderedNodes, workflowHasFilter } from "./graph";
import { FunctionWorkflowPage } from "./FunctionWorkflowPage";
import { useTabularPreview } from "./useTabularPreview";
import { WorkbookSelector } from "./WorkbookSelector";
import { TABULAR_ACCEPT } from "./spreadsheets";
import { WorkflowPortability } from "./WorkflowPortability";
import { workflowExportText } from "./portability";
import {
  workflowArchived,
  workflowMutable,
  workflowPermissions,
  workflowLifecycleChanged,
  type WorkflowState,
} from "./workflowLifecycle";
import {
  ArchivedWorkflowNotice,
  WorkflowEditorDetails,
} from "./WorkflowLifecycleViews";

interface Editor {
  name: string;
  groups: string[];
  groupingMode: "groups" | "whole_file";
  aggregateVersion: string;
  upgradeAggregation: boolean;
  maxRows: number;
  token: string;
  sourceFormat: "csv" | "xlsx";
  sheetName: string;
  headerRow: number;
}
function editor(draft: Draft, etag: string | null): Editor {
  const definition = draft.definition as WorkflowDefinition;
  const ordered = orderedNodes(definition);
  const parser = ordered.find((node) =>
    ["file.read_csv", "file.read_xlsx"].includes(node.type),
  );
  const aggregate = ordered.find((node) => node.type === "table.aggregate");
  const groupBy = aggregate?.config.group_by;
  return {
    name: definition.name,
    groups:
      Array.isArray(groupBy) &&
      groupBy.every((value) => typeof value === "string")
        ? groupBy
        : [],
    groupingMode:
      Array.isArray(groupBy) && !groupBy.length ? "whole_file" : "groups",
    aggregateVersion: aggregate?.type_version ?? "1.0.0",
    upgradeAggregation: false,
    maxRows:
      typeof parser?.config.max_rows === "number"
        ? parser.config.max_rows
        : 10000,
    sourceFormat: parser?.type === "file.read_xlsx" ? "xlsx" : "csv",
    sheetName:
      typeof parser?.config.sheet_name === "string"
        ? parser.config.sheet_name
        : "",
    headerRow:
      typeof parser?.config.header_row === "number"
        ? parser.config.header_row
        : 1,
    token: etag ?? `"${draft.draft_edit_token}"`,
  };
}

export function WorkflowPage() {
  const { workflowId = "" } = useParams();
  return <WorkflowProfile key={workflowId} workflowId={workflowId} />;
}
function WorkflowProfile({ workflowId }: { workflowId: string }) {
  const draft = useQuery({
    queryKey: ["draft", workflowId],
    queryFn: () => request<Draft>(`/api/v1/workflows/${workflowId}/draft`),
  });
  const metadata = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: async () =>
      (await request<WorkflowState>(`/api/v1/workflows/${workflowId}`)).value,
  });
  const published = useQuery({
    queryKey: ["revision", workflowId, metadata.data?.published_revision],
    enabled: !!metadata.data?.published_revision,
    queryFn: async () =>
      (
        await request<Revision>(
          `/api/v1/workflows/${workflowId}/revisions/${metadata.data?.published_revision}`,
        )
      ).value,
  });
  if (draft.error || metadata.error)
    return <ErrorNotice error={draft.error || metadata.error} />;
  if (!draft.data) return <Loading label="Opening workflow…" />;
  if (
    (draft.data.value.definition as WorkflowDefinition).nodes.some((node) =>
      ["python.function", "connector.operation"].includes(node.type),
    ) ||
    (published.data?.definition as WorkflowDefinition | undefined)?.nodes.some(
      (node) => ["python.function", "connector.operation"].includes(node.type),
    )
  )
    return <FunctionWorkflowPage workflowId={workflowId} />;
  return <WorkflowEditor workflowId={workflowId} />;
}

function WorkflowEditor({ workflowId }: { workflowId: string }) {
  const context = useWorkspace();
  const { session, workspace, capabilities, setWorkspace } = context;
  const client = useQueryClient();
  const navigate = useNavigate();
  const [form, setForm] = useState<Editor | null>(null);
  const [artifactId, setArtifactId] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<unknown>(null);
  const [uploading, setUploading] = useState(false);
  const [downloadError, setDownloadError] = useState<unknown>(null);
  const publishIdentity = useRef<CommandIdentity | null>(null);
  const runIdentity = useRef<CommandIdentity | null>(null);
  const uploadIdentity = useRef<CommandIdentity | null>(null);
  const captureCompletion = useCommandScope(workspace.id);
  const metadata = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: async () =>
      (await request<WorkflowState>(`/api/v1/workflows/${workflowId}`)).value,
  });
  const draft = useQuery({
    queryKey: ["draft", workflowId],
    queryFn: () => request<Draft>(`/api/v1/workflows/${workflowId}/draft`),
  });
  const published = useQuery({
    queryKey: ["revision", workflowId, metadata.data?.published_revision],
    enabled: !!metadata.data?.published_revision,
    queryFn: async () =>
      (
        await request<Revision>(
          `/api/v1/workflows/${workflowId}/revisions/${metadata.data?.published_revision}`,
        )
      ).value,
  });
  const validation = useQuery({
    queryKey: ["validation", workflowId, draft.data?.value.draft_edit_token],
    enabled: !!draft.data,
    queryFn: async () =>
      parseValidation(
        (
          await mutate<unknown>(
            `/api/v1/workflows/${workflowId}/validate`,
            session.csrf_token,
          )
        ).value,
      ),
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
    { sheetName: form?.sheetName ?? "", headerRow: form?.headerRow ?? 1 },
  );
  const runs = useQuery({
    queryKey: runHistoryKey(workflowId, 10),
    queryFn: async () =>
      (
        await request<RunSummary[]>(
          `/api/v1/workflows/${workflowId}/runs?limit=10`,
        )
      ).value,
    refetchInterval: (query) =>
      query.state.data?.some((run) => activeRun(run.state)) ? 2000 : false,
  });
  useEffect(() => {
    if (metadata.data) setWorkspace(metadata.data.workspace_id);
  }, [metadata.data, setWorkspace]);
  useEffect(() => {
    if (draft.data && form === null)
      setForm(editor(draft.data.value, draft.data.etag));
  }, [draft.data, form]);
  const archived = workflowArchived(metadata.data);
  const { canEdit, canRun } = workflowPermissions(
    workspace.role,
    metadata.data,
  );
  function refreshArchived(error: unknown) {
    if (workflowLifecycleChanged(error)) void metadata.refetch();
  }
  const definition = draft.data?.value.definition as
    WorkflowDefinition | undefined;
  const filteredDraft = workflowHasFilter(definition);
  const original = draft.data
    ? editor(draft.data.value, draft.data.etag)
    : null;
  const dirty =
    !!form &&
    !!original &&
    (form.name !== original.name ||
      form.sourceFormat !== original.sourceFormat ||
      form.sheetName !== original.sheetName ||
      form.headerRow !== original.headerRow ||
      form.maxRows !== original.maxRows ||
      form.groupingMode !== original.groupingMode ||
      form.upgradeAggregation !== original.upgradeAggregation ||
      JSON.stringify(form.groups) !== JSON.stringify(original.groups));
  const conflict = !!form && !!original && form.token !== original.token;
  const publishedMatches =
    !!published.data &&
    published.data.definition_hash === draft.data?.value.definition_hash;
  const executionAvailable = reportExecutionAvailable(published.data);
  const inputReadiness = reportInputReadiness(preview.data, definition);
  const inputReady = artifact.data?.state === "READY" && inputReadiness.ready;
  const supported = inputReadiness.templateReady;
  const setupBlocked =
    !supported ||
    validation.data?.valid === false ||
    validation.data?.publishable === false;
  const save = useMutation({
    onError: refreshArchived,
    mutationFn: async () => {
      if (!workflowMutable(metadata.data))
        throw new ApiError(409, "WORKFLOW_ARCHIVED");
      if (!form || !definition)
        throw new Error("The workflow is still loading.");
      return mutate<Draft>(
        `/api/v1/workflows/${workflowId}/draft`,
        session.csrf_token,
        draftPatch(form.name, form.groups, form.maxRows, definition, form),
        { method: "PATCH", token: form.token },
      );
    },
    onSuccess: async (result) => {
      client.setQueryData(["draft", workflowId], result);
      setForm(editor(result.value, result.etag));
      await Promise.all([
        client.invalidateQueries({ queryKey: ["workflow", workflowId] }),
        client.invalidateQueries({ queryKey: ["library"] }),
      ]);
    },
  });
  const publish = useMutation({
    onError: refreshArchived,
    mutationFn: async () => {
      if (!workflowMutable(metadata.data))
        throw new ApiError(409, "WORKFLOW_ARCHIVED");
      if (!form) throw new Error("Load the saved draft first.");
      publishIdentity.current = commandIdentity(
        publishIdentity.current,
        JSON.stringify([workflowId, form.token]),
      );
      return (
        await mutate<Revision>(
          `/api/v1/workflows/${workflowId}/publish`,
          session.csrf_token,
          undefined,
          { token: form.token, key: publishIdentity.current.key },
        )
      ).value;
    },
    onSuccess: async () => {
      const fresh = await draft.refetch();
      if (fresh.data) setForm(editor(fresh.data.value, fresh.data.etag));
      await metadata.refetch();
    },
  });
  const run = useMutation({
    onError: refreshArchived,
    mutationFn: async () => {
      if (!workflowMutable(metadata.data))
        throw new ApiError(409, "WORKFLOW_ARCHIVED");
      const isCurrent = captureCompletion();
      const revision = metadata.data?.published_revision;
      if (
        !revision ||
        !artifactId ||
        !inputReadiness.inputName ||
        !inputReady ||
        !validation.data?.valid ||
        !validation.data.publishable
      )
        throw new Error(
          "Publish the workflow and choose a validated source file first.",
        );
      runIdentity.current = commandIdentity(
        runIdentity.current,
        JSON.stringify([workflowId, revision, artifactId]),
      );
      const result = (
        await mutate<Run>(
          `/api/v1/workflows/${workflowId}/runs`,
          session.csrf_token,
          { revision, inputs: { [inputReadiness.inputName]: artifactId } },
          { key: runIdentity.current.key },
        )
      ).value;
      return { result, isCurrent };
    },
    onSuccess: ({ result, isCurrent }) => {
      void client.invalidateQueries({ queryKey: ["runs", workflowId] });
      if (isCurrent()) navigate(`/app/runs/${result.id}`);
    },
  });

  async function upload(file: File | undefined) {
    if (!file || !workflowMutable(metadata.data)) return;
    setUploadError(null);
    const problem = validateFile(file, capabilities.limits.upload_max_bytes);
    if (problem) {
      setUploadError(new Error(problem));
      return;
    }
    setUploading(true);
    setArtifactId(null);
    try {
      const digest = await sha256(file);
      uploadIdentity.current = commandIdentity(
        uploadIdentity.current,
        JSON.stringify([workspace.id, file.name, file.size, digest]),
      );
      const completed = await uploadTabular(
        file,
        workspace.id,
        session.csrf_token,
        digest,
        uploadIdentity.current.key,
      );
      client.setQueryData(["artifact", completed.id], completed);
      setArtifactId(completed.id);
    } catch (error) {
      if (error instanceof ApiError && error.code === "INPUT_EXPIRED")
        uploadIdentity.current = null;
      setUploadError(error);
    } finally {
      setUploading(false);
    }
  }
  async function reload() {
    const result = await draft.refetch();
    if (result.data) setForm(editor(result.data.value, result.data.etag));
    save.reset();
  }
  async function exportWorkflow() {
    if (filteredDraft) {
      setDownloadError(new ApiError(422, "EXPORT_FILTER_UNSUPPORTED"));
      return;
    }
    setDownloadError(null);
    try {
      const raw = await workflowExportText(workflowId, "download");
      const url = URL.createObjectURL(
        new Blob([raw], {
          type: "application/json",
        }),
      );
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "workflow.json";
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      setDownloadError(error);
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    save.mutate();
  }
  if (metadata.isPending || draft.isPending || (!form && !draft.error))
    return <Loading label="Opening your workflow…" />;
  if (metadata.error || draft.error || !metadata.data || !definition || !form)
    return (
      <>
        <WorkflowBack />
        <ErrorNotice
          error={metadata.error || draft.error}
          onRetry={() => {
            void metadata.refetch();
            void draft.refetch();
          }}
        />
      </>
    );
  const fileWorkflow =
    hasFileSteps(definition) ||
    hasFileSteps(published.data?.definition as WorkflowDefinition | undefined);
  const header = (
    <>
      <WorkflowBack />
      <PageHeading
        eyebrow="WORKFLOW"
        title={metadata.data.name}
        action={
          <div className="heading-actions">
            <Link
              className="button button-secondary"
              to={`/app/workflows/${workflowId}/build`}
            >
              {canEdit ? "Edit graph" : "Inspect graph"}
            </Link>
            {planningAvailable(capabilities) &&
              !filteredDraft &&
              canEdit &&
              !dirty &&
              !save.isPending &&
              !publish.isPending && (
                <Link
                  className="button button-secondary"
                  to={`/app/plans?workflow=${workflowId}${artifactId ? `&artifact=${artifactId}` : ""}`}
                >
                  Suggest saved-draft changes
                </Link>
              )}
            <button
              className="button button-secondary"
              type="button"
              disabled={filteredDraft}
              onClick={() => void exportWorkflow()}
            >
              Export workflow
            </button>
            {fileWorkflow && (
              <Link
                className="button button-secondary"
                to={`/app/workflows/${workflowId}/delivery`}
              >
                Delivery authorizations
              </Link>
            )}
            {fileWorkflow && canEdit && metadata.data.published_revision && (
              <Link
                className="button button-secondary"
                to={`/app/schedules?workflow=${workflowId}`}
              >
                Schedule published workflow
              </Link>
            )}
            <Status
              state={
                archived
                  ? "ARCHIVED"
                  : metadata.data.published_revision
                    ? "PUBLISHED"
                    : "DRAFT"
              }
            />
          </div>
        }
      >
        {metadata.data.description ||
          "A saved workflow in your private workspace."}
      </PageHeading>
      {archived && <ArchivedWorkflowNotice />}
      {definition.ui?.guided_builder === true && (
        <WorkflowEditorDetails
          workflow={metadata.data}
          busy={save.isPending}
          fullscreen={false}
        />
      )}
      <ErrorNotice error={downloadError} />
      <WorkflowPortability
        source={{
          workflowId,
          name: metadata.data.name,
          filtered: filteredDraft,
        }}
      />
    </>
  );
  if (!fileWorkflow)
    return (
      <>
        {header}
        <section className="panel">
          <h2>{definition.nodes.length ? "Workflow steps" : "No steps yet"}</h2>
          {definition.nodes.length ? (
            <p>
              Open the graph to review the saved steps and their validation
              results.
            </p>
          ) : canEdit ? (
            <p>Open the graph to add the first step to this workflow.</p>
          ) : null}
        </section>
      </>
    );
  return (
    <>
      {header}
      {setupBlocked && (
        <div className="notice notice-warning" role="status">
          <div>
            <strong>This draft needs setup before report runs</strong>
            <p>
              Check the file reader’s input binding and connect each step in the
              graph. Use a single CSV or XLSX file input for this runner.
            </p>
            <p>
              Review the graph and validation details. Files, connections,
              schedules and authorizations are not copied by import.
            </p>
          </div>
        </div>
      )}
      {conflict && (
        <div className="notice notice-warning" role="alert">
          <div>
            <strong>This draft has changed.</strong>
            <p>
              Reload the saved draft to continue. Reloading replaces your local
              edits.
            </p>
          </div>
          <button
            className="button button-secondary"
            type="button"
            onClick={() => void reload()}
          >
            Reload saved draft
          </button>
        </div>
      )}
      <div className="builder-grid">
        <div className="builder-main">
          <section className="panel" aria-labelledby="steps-heading">
            <div className="section-heading">
              <div>
                <h2 id="steps-heading">Workflow steps</h2>
              </div>
              <span className="muted small">
                {definition.nodes.length} steps
              </span>
            </div>
            <ol className="step-list">
              {orderedNodes(definition).map((node, index) => (
                <li className="step-item" key={node.id}>
                  <span className="step-number" aria-hidden="true">
                    {index + 1}
                  </span>
                  <div>
                    <h3>{node.label}</h3>
                    <p>
                      {["file.read_csv", "file.read_xlsx"].includes(node.type)
                        ? "Validate columns and parse your source file."
                        : node.type === "table.aggregate"
                          ? "Calculate metrics with exact decimal arithmetic."
                          : node.type === "report.render_pdf"
                            ? "Render the calculated metrics as a PDF."
                            : node.type === "artifact.output"
                              ? "Return a private downloadable result."
                              : node.type}
                    </p>
                  </div>
                  <span className="step-kind">
                    {["file.read_csv", "file.read_xlsx"].includes(node.type)
                      ? "Input"
                      : node.type === "artifact.output"
                        ? "Output"
                        : "Process"}
                  </span>
                </li>
              ))}
            </ol>
          </section>
          <section className="panel" aria-labelledby="settings-heading">
            <form onSubmit={submit}>
              <div className="section-heading">
                <div>
                  <p className="eyebrow">MAKE IT YOURS</p>
                  <h2 id="settings-heading">Report settings</h2>
                </div>
                {dirty && (
                  <span className="status status-progress">
                    Unsaved changes
                  </span>
                )}
              </div>
              {supported ? (
                <>
                  <ReportSettings
                    value={form}
                    columns={[
                      ...inputReadiness.requiredColumns,
                      ...(preview.data?.columns.map((column) =>
                        typeof column === "string" ? column : column.name,
                      ) ?? []),
                    ]}
                    disabled={!canEdit || save.isPending || publish.isPending}
                    onChange={(changes) => setForm({ ...form, ...changes })}
                  />
                  <div className="form-footer">
                    <span className="muted small">
                      {dirty
                        ? "Save your changes before publishing."
                        : "Your draft is saved."}
                    </span>
                    {canEdit && (
                      <button
                        className="button"
                        disabled={
                          !dirty ||
                          conflict ||
                          save.isPending ||
                          publish.isPending ||
                          (form.groupingMode === "groups" &&
                            !form.groups.length) ||
                          (form.groupingMode === "whole_file" &&
                            form.aggregateVersion !== "1.1.0" &&
                            !form.upgradeAggregation)
                        }
                      >
                        {save.isPending ? "Saving…" : "Save changes"}
                      </button>
                    )}
                  </div>
                </>
              ) : (
                <p>
                  Open the graph to review and edit this workflow’s
                  configuration.
                </p>
              )}
              <ErrorNotice error={save.error} />
              {save.error instanceof ApiError && save.error.status === 409 && (
                <button
                  className="button button-secondary"
                  type="button"
                  onClick={() => void reload()}
                >
                  Reload saved draft
                </button>
              )}
            </form>
          </section>
          <section className="panel" aria-labelledby="input-heading">
            <div className="section-heading">
              <div>
                <p className="eyebrow">RUN INPUT</p>
                <h2 id="input-heading">Choose your source file</h2>
              </div>
              {artifact.data && <Status state={artifact.data.state} />}
            </div>
            <p className="muted">
              {inputReadiness.requiredColumns.length > 0 && (
                <>
                  Required columns:{" "}
                  <strong>{inputReadiness.requiredColumns.join(", ")}</strong>
                  .{" "}
                </>
              )}
              Use UTF-8 CSV with a header row, or select an XLSX worksheet and
              header row explicitly.
            </p>
            <label
              className={`upload-zone ${uploading ? "uploading" : ""}`}
              htmlFor="source-file"
            >
              <svg viewBox="0 0 32 32" aria-hidden="true">
                <path d="M7 3h12l6 6v20H7zM19 3v7h6M11 18h10M11 23h7" />
              </svg>
              <strong>
                {uploading
                  ? "Uploading your file…"
                  : artifact.data
                    ? "Choose a different source file"
                    : "Select a CSV or XLSX file"}
              </strong>
              <span>
                Up to {bytes(capabilities.limits.upload_max_bytes)} ·{" "}
                {form.maxRows.toLocaleString()} rows
              </span>
              <input
                id="source-file"
                type="file"
                accept={TABULAR_ACCEPT}
                disabled={
                  uploading ||
                  !capabilities.features.artifacts ||
                  !canEdit ||
                  !supported
                }
                onChange={(event) => {
                  void upload(event.target.files?.[0]);
                  event.target.value = "";
                }}
              />
            </label>
            <ErrorNotice
              error={uploadError || artifact.error || preview.error}
            />
            {artifact.data && (
              <div className="file-summary">
                <div>
                  <strong>{artifact.data.file_name}</strong>
                  <span>
                    {bytes(artifact.data.size_bytes)} · expires{" "}
                    {shortDate(artifact.data.expires_at)}
                  </span>
                </div>
                {artifact.data.state === "READY" ? (
                  <span className="success-text">File validated</span>
                ) : artifact.data.state === "REJECTED" ? (
                  <span className="danger-text">
                    {artifact.data.error_code
                      ?.replaceAll("_", " ")
                      .toLowerCase() || "Validation failed"}
                  </span>
                ) : (
                  <span role="status">Checking file structure…</span>
                )}
              </div>
            )}
            {preview.workbook && (
              <WorkbookSelector
                inspection={preview.workbook}
                value={{ sheetName: form.sheetName, headerRow: form.headerRow }}
                disabled={
                  !canEdit || uploading || save.isPending || publish.isPending
                }
                onChange={(selection) => setForm({ ...form, ...selection })}
              />
            )}
            {preview.workbook && form.sourceFormat !== "xlsx" && (
              <p className="field-help danger-text">
                Change Source format to XLSX and save the worksheet/header
                settings before publishing and running this workbook.
              </p>
            )}
            {preview.data && !inputReadiness.sourceMatches && (
              <p className="field-help danger-text">
                The selected file format, worksheet or header does not match the
                saved source step. Save and publish matching settings before
                running.
              </p>
            )}
            {preview.data && (
              <div className="preview-container">
                <div className="preview-heading">
                  <strong>Input preview</strong>
                  <span>
                    {preview.data.row_count.toLocaleString()} data rows
                    {preview.data.truncated ? " · partial preview" : ""}
                  </span>
                </div>
                <div className="table-scroll">
                  <table>
                    <thead>
                      <tr>
                        {preview.data.columns.map((column, index) => (
                          <th key={index}>
                            {typeof column === "string" ? column : column.name}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {preview.data.rows.map((row, index) => (
                        <tr key={index}>
                          {row.map((value, column) => (
                            <td key={column}>{String(value ?? "")}</td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </section>
          {runs.data?.length ? (
            <section className="panel">
              <div className="section-heading">
                <h2>Recent runs</h2>
                <Link
                  className="text-link"
                  to={`/app/runs?workflow=${workflowId}`}
                >
                  View history
                </Link>
              </div>
              <div className="recent-runs">
                {runs.data.slice(0, 3).map((item) => (
                  <Link key={item.id} to={`/app/runs/${item.id}`}>
                    <Status state={item.state} />
                    <span>Version {item.revision}</span>
                    <span>{shortDate(item.created_at)}</span>
                    <span className="text-link">View run</span>
                  </Link>
                ))}
              </div>
            </section>
          ) : null}
        </div>
        <aside className="builder-aside">
          <section className="panel run-panel" aria-labelledby="ready-heading">
            <p className="eyebrow">NEXT STEP</p>
            <h2 id="ready-heading">Ready when you are</h2>
            <p className="muted">
              Publish the saved workflow, then run it with your validated file.
            </p>
            <div className="readiness">
              <span className={draft.data?.value.valid ? "ready" : ""}>
                {draft.data?.value.valid ? "✓" : "○"}
              </span>
              <span>Workflow configuration</span>
              <strong>
                {draft.data?.value.valid ? "Valid" : "Needs attention"}
              </strong>
            </div>
            <div className="readiness">
              <span className={inputReady ? "ready" : ""}>
                {inputReady ? "✓" : "○"}
              </span>
              <span>Input file</span>
              <strong>
                {inputReady
                  ? "Ready"
                  : artifact.data?.state === "READY"
                    ? preview.isPending
                      ? "Checking preview"
                      : "Needs attention"
                    : "Choose source file"}
              </strong>
            </div>
            {validation.data?.issues.length ? (
              <div className="validation-list" role="status">
                <strong>Before you publish</strong>
                <ul>
                  {validation.data.issues.slice(0, 6).map((issue, index) => (
                    <li key={index}>{issue.message}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            <ErrorNotice
              error={
                validation.error ||
                published.error ||
                publish.error ||
                run.error
              }
            />
            {canEdit && (
              <button
                type="button"
                className="button button-secondary button-wide"
                disabled={
                  publish.isPending ||
                  save.isPending ||
                  dirty ||
                  conflict ||
                  !validation.data?.publishable
                }
                onClick={() => publish.mutate()}
              >
                {publish.isPending
                  ? "Publishing…"
                  : metadata.data.published_revision
                    ? "Publish current draft"
                    : "Publish workflow"}
              </button>
            )}
            <button
              type="button"
              className="button button-wide"
              disabled={
                !canRun ||
                run.isPending ||
                save.isPending ||
                publish.isPending ||
                dirty ||
                conflict ||
                !metadata.data.published_revision ||
                !publishedMatches ||
                !executionAvailable ||
                !inputReady ||
                !validation.data?.valid ||
                !validation.data.publishable ||
                !capabilities.features.execution
              }
              onClick={() => run.mutate()}
            >
              {run.isPending ? "Starting report…" : "Run report"}
            </button>
            {metadata.data.published_revision && !publishedMatches && (
              <p className="field-help">
                Publish your saved changes before running this configuration.
              </p>
            )}
            {published.data && publishedMatches && (
              <PublishedExecutionNotice available={executionAvailable} />
            )}
            {inputReadiness.missingColumns.length > 0 && (
              <p className="field-help danger-text">
                The file is missing required columns:{" "}
                {inputReadiness.missingColumns.join(", ")}. Upload a corrected
                source file.
              </p>
            )}
            {inputReadiness.rowLimitExceeded && (
              <p className="field-help danger-text">
                This file has {preview.data?.row_count.toLocaleString()} rows;
                the saved workflow permits{" "}
                {inputReadiness.maxRows.toLocaleString()}. Increase the row
                limit, save and publish, or choose a smaller source file.
              </p>
            )}
            {metadata.data.published_revision && (
              <p className="field-help">
                Runs use published version {metadata.data.published_revision}.
                Later edits stay in the draft until you publish again.
              </p>
            )}
            {!capabilities.features.execution && (
              <p className="field-help">
                Report execution is not available in this deployment yet.
              </p>
            )}
          </section>
        </aside>
      </div>
    </>
  );
}
