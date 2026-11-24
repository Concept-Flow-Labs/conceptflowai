import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { useWorkspace } from "./App";
import {
  commandIdentity,
  mutate,
  parseValidation,
  request,
  type CommandIdentity,
  type Draft,
  type Revision,
  type Run,
  type RunSummary,
} from "./api";
import { JsonInputForm, ValidationIssues } from "./FunctionFields";
import {
  emptyObjectSchema,
  functionWorkflow,
  valueIssues,
  type FunctionCheck,
} from "./functionSchemas";
import {
  functionHistoryPollingInterval,
  functionPreflightCurrent,
  functionPreflightKey,
} from "./functionRuns";
import { ErrorNotice, Loading, PageHeading, Status, shortDate } from "./ui";
import { workflowPermissions, type WorkflowState } from "./workflowLifecycle";
import {
  ArchivedWorkflowNotice,
  WorkflowEditorDetails,
} from "./WorkflowLifecycleViews";
import { inputExample } from "./guidedWorkflow";
import { JsonTriggers } from "./JsonTriggers";
import { hasFileSteps } from "./graph";
import { useCommandScope } from "./useCommandScope";

export function FunctionWorkflowPage({ workflowId }: { workflowId: string }) {
  const { session, workspace, setWorkspace, capabilities } = useWorkspace();
  const client = useQueryClient();
  const capture = useCommandScope(workspace.id);
  const navigate = useNavigate();
  const [inputs, setInputs] = useState<Record<string, unknown>>({});
  const publishIdentity = useRef<CommandIdentity | null>(null),
    runIdentity = useRef<CommandIdentity | null>(null);
  const metadata = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: async () =>
      (await request<WorkflowState>(`/api/v1/workflows/${workflowId}`)).value,
  });
  const draft = useQuery({
    queryKey: ["draft", workflowId],
    queryFn: () => request<Draft>(`/api/v1/workflows/${workflowId}/draft`),
  });
  const retired = hasFileSteps(
    draft.data?.value.definition as WorkflowDefinition | undefined,
  );
  const guided =
    (draft.data?.value.definition as WorkflowDefinition | undefined)?.ui
      ?.guided_builder === true;
  const revision = useQuery({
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
    enabled: !!draft.data && !guided && !retired,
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
  const history = useQuery({
    queryKey: ["function-runs", workflowId],
    queryFn: async () =>
      (
        await request<RunSummary[]>(
          `/api/v1/workflows/${workflowId}/runs?limit=20`,
        )
      ).value,
    refetchInterval: (query) =>
      functionHistoryPollingInterval(query.state.data),
  });
  useEffect(() => {
    if (metadata.data) setWorkspace(metadata.data.workspace_id);
  }, [metadata.data, setWorkspace]);
  const definition = revision.data?.definition as
    WorkflowDefinition | undefined;
  const schema = definition?.input_schema ?? emptyObjectSchema;
  const permissions = workflowPermissions(workspace.role, metadata.data);
  const key = functionPreflightKey(
    workflowId,
    revision.data?.revision,
    revision.data?.execution_hash,
    draft.data?.value.draft_edit_token,
    inputs,
  );
  const keyRef = useRef(key);
  keyRef.current = key;
  const preflight = useMutation({
    mutationFn: async () => {
      if (!revision.data || !functionWorkflow(definition))
        throw new Error("Publish a valid JSON workflow first.");
      const captured = key;
      const result = (
        await mutate<FunctionCheck>(
          `/api/v1/workflows/${workflowId}/preflight`,
          session.csrf_token,
          { revision: revision.data.revision, inputs },
        )
      ).value;
      return { key: captured, result };
    },
  });
  const ready =
    functionPreflightCurrent(
      preflight.data,
      key,
      revision.data?.execution_hash,
    ) && valueIssues(schema, inputs).length === 0;
  const publish = useMutation({
    mutationFn: async () => {
      if (!draft.data || !permissions.canEdit || !validation.data?.publishable)
        throw new Error(
          "Save and validate the complete draft before publication.",
        );
      publishIdentity.current = commandIdentity(
        publishIdentity.current,
        JSON.stringify([workflowId, draft.data.value.draft_edit_token]),
      );
      return mutate<Revision>(
        `/api/v1/workflows/${workflowId}/publish`,
        session.csrf_token,
        undefined,
        {
          token: draft.data.etag ?? `"${draft.data.value.draft_edit_token}"`,
          key: publishIdentity.current.key,
        },
      );
    },
    onSuccess: async () => {
      preflight.reset();
      await Promise.all([
        metadata.refetch(),
        draft.refetch(),
        client.invalidateQueries({ queryKey: ["library"] }),
      ]);
    },
  });
  const run = useMutation({
    mutationFn: async () => {
      const isCurrent = capture();
      if (
        !permissions.canRun ||
        !revision.data ||
        (!guided && !ready) ||
        valueIssues(schema, inputs).length ||
        keyRef.current !== key
      )
        throw new Error(
          "Validate the current exact revision and inputs before Run.",
        );
      if (guided) {
        const check = await preflight.mutateAsync();
        if (
          !functionPreflightCurrent(check, key, revision.data.execution_hash) ||
          keyRef.current !== key ||
          !isCurrent()
        )
          return null;
      }
      const body = { revision: revision.data.revision, inputs };
      runIdentity.current = commandIdentity(
        runIdentity.current,
        JSON.stringify([workflowId, body]),
      );
      const result = (
        await mutate<Run>(
          `/api/v1/workflows/${workflowId}/runs`,
          session.csrf_token,
          body,
          { key: runIdentity.current.key },
        )
      ).value;
      return { result, isCurrent };
    },
    onSuccess: (completed) => {
      if (!completed) return;
      const { result, isCurrent } = completed;
      void client.invalidateQueries({
        queryKey: ["function-runs", workflowId],
      });
      if (isCurrent()) navigate(`/app/runs/${result.id}`);
    },
  });
  if (metadata.error || draft.error)
    return <ErrorNotice error={metadata.error || draft.error} />;
  if (!metadata.data || !draft.data)
    return <Loading label="Opening JSON workflow…" />;
  if (retired)
    return (
      <>
        <PageHeading eyebrow="WORKFLOW" title={metadata.data.name}>
          This workflow uses retired file report steps and cannot be run.
        </PageHeading>
        {metadata.data.lifecycle_state === "ARCHIVED" && (
          <ArchivedWorkflowNotice />
        )}
        <WorkflowEditorDetails
          workflow={metadata.data}
          busy={false}
          fullscreen={false}
        />
        <Link to="/app/runs">Open run history</Link>
      </>
    );
  return (
    <div>
      <PageHeading
        eyebrow="JSON WORKFLOW"
        title={metadata.data.name}
        action={
          <Link className="button" to={`/app/workflows/${workflowId}/build`}>
            {permissions.canEdit ? "Edit" : "Inspect graph and steps"}
          </Link>
        }
      >
        Run Python functions and connector operations on typed inputs, then view
        or download the result. External changes require approval during the
        run.
      </PageHeading>
      {metadata.data.lifecycle_state === "ARCHIVED" && (
        <ArchivedWorkflowNotice />
      )}
      {guided ? (
        <WorkflowEditorDetails
          workflow={metadata.data}
          busy={run.isPending}
          fullscreen={false}
        />
      ) : (
        <section className="panel">
          <h2>Saved draft</h2>
          <ValidationIssues
            issues={(validation.data?.issues ?? []).map((issue) => ({
              ...issue,
              path: issue.path ?? "/workflow",
            }))}
          />
          {validation.data?.publishable && (
            <p className="success-text">Saved draft is ready to publish.</p>
          )}
          <ErrorNotice error={validation.error || publish.error} />
          <button
            type="button"
            className="button button-secondary"
            disabled={
              !permissions.canEdit ||
              !validation.data?.publishable ||
              publish.isPending
            }
            onClick={() => publish.mutate()}
          >
            Publish saved draft
          </button>
          <p className="field-help">
            Review each source in the builder. Source approval and a configured
            isolated runner are required for execution.
          </p>
        </section>
      )}
      <section className="panel">
        <h2>Manual run</h2>
        {revision.data ? (
          <p>
            Runs immutable version {revision.data.revision}, execution{" "}
            {revision.data.execution_hash.slice(0, 12)}… Draft edits require a
            new publication.
          </p>
        ) : (
          <p>Publish the saved draft to collect inputs and run it.</p>
        )}
        <ErrorNotice error={revision.error} />
        {revision.data && (
          <JsonInputForm
            key={`${revision.data.revision}:${revision.data.definition_hash}`}
            schema={schema}
            value={inputs}
            onChange={(value) => {
              setInputs(value);
              preflight.reset();
            }}
            disabled={!permissions.canRun || run.isPending}
          />
        )}
        {guided &&
          revision.data &&
          !!valueIssues(schema, inputs).length &&
          inputExample(schema) && (
            <details open>
              <summary>Example input</summary>
              <pre>{inputExample(schema)}</pre>
            </details>
          )}
        <div className="button-row">
          {!guided && (
            <button
              type="button"
              className="button button-secondary"
              disabled={
                !revision.data ||
                !permissions.canRun ||
                (definition?.nodes.some(
                  (node) => node.type === "python.function",
                ) &&
                  !capabilities.features.custom_python) ||
                preflight.isPending ||
                valueIssues(schema, inputs).length > 0
              }
              onClick={() => preflight.mutate()}
            >
              {preflight.isPending ? "Validating…" : "Validate before Run"}
            </button>
          )}
          <button
            type="button"
            className="button"
            disabled={
              (guided
                ? !revision.data || !!valueIssues(schema, inputs).length
                : !ready) ||
              !permissions.canRun ||
              run.isPending ||
              preflight.isPending
            }
            onClick={() => run.mutate()}
          >
            {run.isPending
              ? "Starting…"
              : guided
                ? "Run Workflow"
                : "Run validated version"}
          </button>
        </div>
        <ErrorNotice error={preflight.error || run.error} />
        {preflight.data?.key === key && (
          <>
            <ValidationIssues
              issues={preflight.data.result.issues}
              count={preflight.data.result.issue_count}
            />
            {ready && !guided && (
              <p className="success-text">
                Current revision, inputs and isolated runner passed preflight.
                Admission repeats these checks.
              </p>
            )}
          </>
        )}
        {!guided && preflight.data && preflight.data.key !== key && (
          <p role="status">
            Inputs or workflow changed. Validate again before running.
          </p>
        )}
      </section>
      {revision.data && (
        <JsonTriggers
          disabled={!permissions.canEdit}
          workflowId={workflowId}
          revision={revision.data.revision}
          executionHash={revision.data.execution_hash}
          inputSchema={schema}
          initialInputs={inputs}
        />
      )}
      <section className="panel">
        <h2>Recent runs</h2>
        <ErrorNotice error={history.error} />
        {history.data?.length ? (
          <ul>
            {history.data.map((item) => (
              <li key={item.id}>
                <Link to={`/app/runs/${item.id}`}>
                  Version {item.revision} · {shortDate(item.created_at)}
                </Link>{" "}
                <Status state={item.state} />
              </li>
            ))}
          </ul>
        ) : (
          <p>No runs yet.</p>
        )}
      </section>
    </div>
  );
}
