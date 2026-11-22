import { useEffect, useRef, useState } from "react";
import {
  Link,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { workflowArchived, workflowMutable } from "./workflowLifecycle";
import { ArchivedWorkflowNotice } from "./WorkflowLifecycleViews";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type Revision,
  type Workflow,
} from "./api";
import {
  activationReviewKey,
  buildRecurrence,
  canManageRepeating,
  collectionMatchesRevision,
  recurrenceLabel,
  pinnedOccurrencePreview,
  scheduleCanActivate,
  type InputCollection,
  type RecurrenceForm,
  type Schedule,
  type ScheduleCreateRequest,
  type ScheduleOccurrence,
  type SchedulePreview,
} from "./scheduling";
import {
  ArchivedSchedulePauseNotice,
  CollectionScope,
  OccurrenceHistory,
  OccurrencePreview,
  RecurrenceEditor,
  RepeatingDisabled,
} from "./SchedulingViews";
import { bytes, Empty, ErrorNotice, Loading, PageHeading, Status } from "./ui";
import { usageUtc } from "./usage";
import { useCommandScope } from "./useCommandScope";
export function SchedulesPage() {
  const { scheduleId } = useParams();
  const { workspace } = useWorkspace();
  const [search] = useSearchParams();
  return scheduleId ? (
    <ScheduleDetail key={scheduleId} scheduleId={scheduleId} />
  ) : (
    <SchedulesLibrary
      key={`${workspace.id}:${search.get("workflow") ?? ""}`}
      initialWorkflow={search.get("workflow") ?? ""}
    />
  );
}
function initialRule(): RecurrenceForm {
  return {
    kind: "daily",
    timezone: "",
    localTime: "09:00",
    intervalMinutes: 60,
    anchorUtc: new Date().toISOString().slice(0, 16),
    weekdays: [],
    dayOfMonth: 1,
  };
}
function SchedulesLibrary({ initialWorkflow }: { initialWorkflow: string }) {
  const { workspace, session, capabilities, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const capture = useCommandScope(workspace.id);
  const identity = useRef<CommandIdentity | null>(null);
  const [workflowId, setWorkflowId] = useState(initialWorkflow);
  const [revisionNumber, setRevisionNumber] = useState("");
  const [collectionId, setCollectionId] = useState("");
  const [form, setForm] = useState(initialRule);
  const allowed = canManageRepeating(workspace.role);
  const enabled = capabilities.features.schedules;
  const schedules = useQuery({
    queryKey: ["schedules", workspace.id],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<Schedule[]>(
          `/api/v1/workspaces/${workspace.id}/schedules?limit=100`,
        )
      ).value,
    refetchInterval: (query) =>
      query.state.data?.some((item) => item.state === "ACTIVE") ? 10000 : false,
  });
  const workflows = useInfiniteQuery({
    queryKey: ["schedule-workflows", workspace.id, session.user_id],
    enabled: allowed,
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) =>
      (
        await request<Workflow[]>(
          `/api/v1/workspaces/${workspace.id}/workflows?limit=50${pageParam ? `&before=${pageParam}` : ""}`,
        )
      ).value,
    getNextPageParam: (last) =>
      last.length === 50 ? last.at(-1)?.id : undefined,
  });
  const selectedWorkflow = useQuery({
    queryKey: ["workflow", workflowId],
    enabled: allowed && !!workflowId,
    queryFn: async () =>
      (await request<Workflow>(`/api/v1/workflows/${workflowId}`)).value,
  });
  useEffect(() => {
    if (selectedWorkflow.data) setWorkspace(selectedWorkflow.data.workspace_id);
  }, [selectedWorkflow.data, setWorkspace]);
  const revisions = useInfiniteQuery({
    queryKey: ["schedule-revisions", workflowId],
    enabled: allowed && !!workflowId,
    initialPageParam: undefined as number | undefined,
    queryFn: async ({ pageParam }) =>
      (
        await request<Revision[]>(
          `/api/v1/workflows/${workflowId}/revisions?limit=50${pageParam ? `&before=${pageParam}` : ""}`,
        )
      ).value,
    getNextPageParam: (last) =>
      last.length === 50 ? last.at(-1)?.revision : undefined,
  });
  const collections = useQuery({
    queryKey: ["input-collections", workspace.id],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<InputCollection[]>(
          `/api/v1/workspaces/${workspace.id}/input-collections?limit=100`,
        )
      ).value,
  });
  const options = workflows.data?.pages.flat() ?? [];
  const workflowOptions =
    selectedWorkflow.data &&
    !options.some((item) => item.id === selectedWorkflow.data.id)
      ? [selectedWorkflow.data, ...options]
      : options;
  const revision = revisions.data?.pages
    .flat()
    .find((item) => String(item.revision) === revisionNumber);
  const collection = collections.data?.find((item) => item.id === collectionId);
  let rule: ReturnType<typeof buildRecurrence> | null = null;
  try {
    rule = buildRecurrence(form);
  } catch {
    /* Field validation remains visible when preview is requested. */
  }
  const ruleKey = rule ? JSON.stringify(rule) : "";
  const preview = useMutation({
    mutationFn: async () => {
      const recurrence = buildRecurrence(form);
      const key = JSON.stringify(recurrence);
      const value = (
        await mutate<SchedulePreview>(
          "/api/v1/schedules/preview",
          session.csrf_token,
          { recurrence, count: 5 },
        )
      ).value;
      return { key, value };
    },
  });
  const currentPreview =
    preview.data?.key === ruleKey ? preview.data.value : undefined;
  const create = useMutation({
    mutationFn: async () => {
      if (
        !allowed ||
        !enabled ||
        !rule ||
        !currentPreview ||
        !revision?.execution_available ||
        !collection ||
        !collectionMatchesRevision(collection, revision) ||
        selectedWorkflow.data?.workspace_id !== workspace.id ||
        !workflowMutable(selectedWorkflow.data)
      )
        throw new Error(
          "Choose a compatible published version and collection, then preview the exact recurrence before saving.",
        );
      const payload: ScheduleCreateRequest = {
        workflow_id: workflowId,
        revision: revision.revision,
        execution_hash: revision.execution_hash,
        collection_id: collection.id,
        collection_policy_version: collection.policy_version,
        recurrence: rule,
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspace.id, payload]),
      );
      const current = capture();
      const result = (
        await mutate<Schedule>(
          `/api/v1/workspaces/${workspace.id}/schedules`,
          session.csrf_token,
          payload,
          { key: identity.current.key },
        )
      ).value;
      return { result, current };
    },
    onSuccess: ({ result, current }) => {
      void client.invalidateQueries({ queryKey: ["schedules", workspace.id] });
      if (current()) navigate(`/app/schedules/${result.id}`);
    },
    onError: (error) => {
      if (error instanceof ApiError && [409, 422].includes(error.status)) {
        void collections.refetch();
        void selectedWorkflow.refetch();
        void revisions.refetch();
      }
    },
  });
  if (!allowed)
    return (
      <Empty title="Schedule access is restricted">
        A workspace owner, admin or builder can manage scheduled runs.
      </Empty>
    );
  return (
    <>
      <PageHeading eyebrow="REPEAT WITH FRESH INPUT" title="Schedules">
        Schedule a file-based workflow using a published version and an input
        collection. For workflows with JSON inputs, configure the timer on the
        workflow page.
      </PageHeading>
      {workflowArchived(selectedWorkflow.data) && <ArchivedWorkflowNotice />}
      {!enabled && <RepeatingDisabled />}
      <ErrorNotice
        error={schedules.error}
        onRetry={() => void schedules.refetch()}
      />
      <section className="panel recent-runs">
        <h2>Your saved schedules</h2>
        {schedules.isPending ? (
          <Loading label="Loading schedules…" />
        ) : schedules.data?.length ? (
          schedules.data.map((schedule) => (
            <Link key={schedule.id} to={`/app/schedules/${schedule.id}`}>
              <Status state={schedule.state} />
              <span>
                Published version {schedule.revision} ·{" "}
                {recurrenceLabel(schedule.recurrence)}
              </span>
              <span>
                {schedule.next_due_at
                  ? usageUtc(schedule.next_due_at)
                  : "No active next occurrence"}
              </span>
              <span className="text-link">Review schedule</span>
            </Link>
          ))
        ) : (
          <p className="muted">No schedule has been saved.</p>
        )}
        <p className="field-help">Showing up to 100 schedules.</p>
      </section>
      <form
        className="panel planning-form"
        aria-label="Create recurring schedule"
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <h2>Save a schedule for review</h2>
        <fieldset disabled={create.isPending}>
          <legend className="sr-only">Pinned workflow and fresh input</legend>
          <label htmlFor="schedule-workflow">Workflow</label>
          <select
            id="schedule-workflow"
            required
            value={workflowId}
            onChange={(event) => {
              setWorkflowId(event.target.value);
              setRevisionNumber("");
              setCollectionId("");
            }}
          >
            <option value="">Choose a workflow</option>
            {workflowOptions.map((workflow) => (
              <option
                value={workflow.id}
                key={workflow.id}
                disabled={
                  !workflow.published_revision || !workflowMutable(workflow)
                }
              >
                {workflow.name}
                {!workflow.published_revision
                  ? " · publish a version first"
                  : ""}
              </option>
            ))}
          </select>
          {workflows.hasNextPage && (
            <button
              className="button button-small button-secondary"
              type="button"
              disabled={workflows.isFetchingNextPage}
              onClick={() => void workflows.fetchNextPage()}
            >
              Load more workflows
            </button>
          )}
          <label htmlFor="schedule-revision">Published version to pin</label>
          <select
            id="schedule-revision"
            required
            value={revisionNumber}
            disabled={!workflowId}
            onChange={(event) => {
              setRevisionNumber(event.target.value);
              setCollectionId("");
            }}
          >
            <option value="">Choose a published version explicitly</option>
            {revisions.data?.pages.flat().map((version) => (
              <option
                value={version.revision}
                key={version.revision}
                disabled={!version.execution_available}
              >
                Version {version.revision}
                {!version.execution_available
                  ? " · implementation unavailable"
                  : ""}
              </option>
            ))}
          </select>
          {revisions.hasNextPage && (
            <button
              className="button button-small button-secondary"
              type="button"
              disabled={revisions.isFetchingNextPage}
              onClick={() => void revisions.fetchNextPage()}
            >
              Load older published versions
            </button>
          )}
          <p className="field-help">
            Publishing a later version does not redirect this schedule. Draft
            changes are never selected automatically.
          </p>
          <label htmlFor="schedule-collection">Fresh-input collection</label>
          <select
            id="schedule-collection"
            value={collectionId}
            required
            onChange={(event) => setCollectionId(event.target.value)}
            disabled={!revision}
          >
            <option value="">Choose a compatible collection</option>
            {collections.data?.map((item) => (
              <option
                value={item.id}
                key={item.id}
                disabled={
                  !revision || !collectionMatchesRevision(item, revision)
                }
              >
                {item.name} · {item.source_format.toUpperCase()} · policy{" "}
                {item.policy_version}
                {!revision || !collectionMatchesRevision(item, revision)
                  ? " · incompatible or paused"
                  : ""}
              </option>
            ))}
          </select>
          <Link className="text-link" to="/app/inputs">
            Create or inspect input collections
          </Link>
          {collection && <CollectionScope collection={collection} />}
          <RecurrenceEditor
            value={form}
            disabled={create.isPending}
            onChange={(changes) => setForm({ ...form, ...changes })}
          />
          <button
            className="button button-secondary"
            type="button"
            disabled={preview.isPending}
            onClick={() => preview.mutate()}
          >
            {preview.isPending ? "Calculating…" : "Preview next occurrences"}
          </button>
          {currentPreview && <OccurrencePreview preview={currentPreview} />}
          <button
            className="button"
            type="submit"
            disabled={
              !workflowMutable(selectedWorkflow.data) ||
              !enabled ||
              create.isPending ||
              !rule ||
              !currentPreview ||
              !revision?.execution_available ||
              !collection ||
              !collectionMatchesRevision(collection, revision)
            }
          >
            {create.isPending
              ? "Saving…"
              : "Save schedule for activation review"}
          </button>
        </fieldset>
        <ErrorNotice
          error={
            workflows.error ||
            selectedWorkflow.error ||
            revisions.error ||
            collections.error ||
            preview.error ||
            create.error
          }
        />
        <p className="field-help">
          Activation is separate. Creating this record does not authorize email,
          external actions or a schedule for another workflow version.
        </p>
      </form>
    </>
  );
}
function ScheduleDetail({ scheduleId }: { scheduleId: string }) {
  const { workspace, session, capabilities, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const [reviewed, setReviewed] = useState("");
  const schedule = useQuery({
    queryKey: ["schedule", scheduleId],
    queryFn: () => request<Schedule>(`/api/v1/schedules/${scheduleId}`),
    refetchInterval: (query) =>
      query.state.data?.value.state === "ACTIVE" ? 5000 : false,
  });
  const collectionId = schedule.data?.value.collection_id;
  const collection = useQuery({
    queryKey: ["input-collection", collectionId],
    enabled: !!collectionId,
    queryFn: () =>
      request<InputCollection>(`/api/v1/input-collections/${collectionId}`),
  });
  const workflow = useQuery({
    queryKey: ["workflow", schedule.data?.value.workflow_id],
    enabled: !!schedule.data,
    queryFn: async () =>
      (
        await request<Workflow>(
          `/api/v1/workflows/${schedule.data?.value.workflow_id}`,
        )
      ).value,
  });
  const workflowUnavailable =
    workflow.error instanceof ApiError &&
    workflow.error.code === "WORKFLOW_NOT_FOUND";
  const revision = useQuery({
    queryKey: [
      "revision",
      schedule.data?.value.workflow_id,
      schedule.data?.value.revision,
    ],
    enabled: !!schedule.data && !workflowUnavailable,
    queryFn: async () =>
      (
        await request<Revision>(
          `/api/v1/workflows/${schedule.data?.value.workflow_id}/revisions/${schedule.data?.value.revision}`,
        )
      ).value,
  });
  const preview = useQuery({
    queryKey: [
      "schedule-preview",
      scheduleId,
      schedule.data?.value.state_version,
    ],
    enabled: !!schedule.data,
    queryFn: async () =>
      (
        await mutate<SchedulePreview>(
          "/api/v1/schedules/preview",
          session.csrf_token,
          { recurrence: schedule.data?.value.recurrence, count: 5 },
        )
      ).value,
  });
  const occurrencePages = useInfiniteQuery({
    queryKey: ["schedule-occurrences", scheduleId],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) =>
      (
        await request<ScheduleOccurrence[]>(
          `/api/v1/schedules/${scheduleId}/occurrences?limit=100${pageParam ? `&before=${pageParam}` : ""}`,
        )
      ).value,
    getNextPageParam: (last) =>
      last.length === 100 ? last.at(-1)?.id : undefined,
    refetchInterval: schedule.data?.value.state === "ACTIVE" ? 5000 : false,
  });
  const occurrences = {
    ...occurrencePages,
    data: occurrencePages.data?.pages.flat(),
  };
  useEffect(() => {
    if (schedule.data) setWorkspace(schedule.data.value.workspace_id);
  }, [schedule.data, setWorkspace]);
  const reviewPreview =
    preview.data && schedule.data
      ? pinnedOccurrencePreview(
          preview.data,
          schedule.data.value.misfire_grace_seconds,
        )
      : undefined;
  const reviewKey = schedule.data
    ? activationReviewKey(
        schedule.data.value,
        schedule.data.etag,
        collection.data?.value,
        reviewPreview,
      )
    : "";
  const allowed =
    !!schedule.data &&
    workspace.id === schedule.data.value.workspace_id &&
    canManageRepeating(workspace.role);
  const enabled = capabilities.features.schedules;
  const change = useMutation({
    mutationFn: async (action: "activate" | "pause") => {
      if (!allowed || !schedule.data?.etag)
        throw new Error("Refresh this schedule before changing its state.");
      if (
        action === "activate" &&
        (!workflowMutable(workflow.data) ||
          !enabled ||
          reviewed !== reviewKey ||
          !reviewPreview ||
          preview.error ||
          !revision.data?.execution_available ||
          !scheduleCanActivate(schedule.data.value, collection.data?.value))
      )
        throw new Error(
          "Review the current pinned workflow, input policy, occurrence preview and limits before activation.",
        );
      return mutate<Schedule>(
        `/api/v1/schedules/${scheduleId}/${action}`,
        session.csrf_token,
        action === "activate"
          ? { scope_hash: schedule.data.value.scope_hash }
          : undefined,
        { token: schedule.data.etag },
      );
    },
    onSuccess: (result) => {
      setReviewed("");
      client.setQueryData(["schedule", scheduleId], result);
      void client.invalidateQueries({ queryKey: ["schedules"] });
      void occurrences.refetch();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setReviewed("");
        void workflow.refetch();
        void schedule.refetch();
        void collection.refetch();
        void preview.refetch();
      }
    },
  });
  if (schedule.isPending)
    return <Loading label="Loading schedule activation review…" />;
  if (schedule.error || !schedule.data)
    return (
      <ErrorNotice
        error={schedule.error}
        onRetry={() => void schedule.refetch()}
      />
    );
  const value = schedule.data.value;
  const canActivate =
    workflowMutable(workflow.data) &&
    allowed &&
    enabled &&
    !!reviewPreview &&
    !preview.error &&
    revision.data?.execution_available &&
    scheduleCanActivate(value, collection.data?.value);
  return (
    <>
      <Link className="text-link breadcrumb" to="/app/schedules">
        All schedules
      </Link>
      <PageHeading
        eyebrow={`PINNED WORKFLOW VERSION ${value.revision}`}
        title={workflow.data?.name ?? "Workflow schedule"}
        action={<Status state={value.state} />}
      >
        {recurrenceLabel(value.recurrence)}
      </PageHeading>
      {workflowArchived(workflow.data) && <ArchivedWorkflowNotice />}
      {!enabled && <RepeatingDisabled />}
      <ErrorNotice
        error={
          change.error ||
          (!workflowUnavailable && (workflow.error || revision.error)) ||
          collection.error ||
          preview.error
        }
        onRetry={() => {
          void schedule.refetch();
          void collection.refetch();
          void preview.refetch();
        }}
      />
      {workflowUnavailable ? (
        <div className="notice notice-warning" role="status">
          <div>
            <strong>Workflow unavailable</strong>
            <p>
              This schedule can’t be reactivated. You can still review past
              occurrences below.
            </p>
          </div>
        </div>
      ) : value.error_code === "WORKFLOW_ARCHIVED" ? (
        <ArchivedSchedulePauseNotice />
      ) : value.error_code ? (
        <ErrorNotice error={new ApiError(409, value.error_code)} />
      ) : null}
      <section className="panel">
        <h2>Exact recurring authority</h2>
        <dl className="detail-list">
          <div>
            <dt>Published version</dt>
            <dd>
              {value.revision}
              {!workflowUnavailable && (
                <>
                  {" "}
                  ·{" "}
                  <Link
                    className="text-link"
                    to={`/app/workflows/${value.workflow_id}`}
                  >
                    Open workflow
                  </Link>
                </>
              )}
            </dd>
          </div>
          <div>
            <dt>Input collection</dt>
            <dd>
              <Link
                className="text-link"
                to={`/app/inputs/${value.collection_id}`}
              >
                {collection.data?.value.name ?? "Open pinned collection"}
              </Link>{" "}
              · policy {value.collection_policy_version}
            </dd>
          </div>
          <div>
            <dt>Timezone</dt>
            <dd>{value.recurrence.timezone}</dd>
          </div>
          <div>
            <dt>Pinned missed-run grace</dt>
            <dd>{value.misfire_grace_seconds} seconds</dd>
          </div>
          <div>
            <dt>Next active occurrence</dt>
            <dd>
              {value.next_due_at ? usageUtc(value.next_due_at) : "Not active"}
            </dd>
          </div>
          <div>
            <dt>Active execution timeout</dt>
            <dd>{value.run_timeout_seconds} seconds</dd>
          </div>
          <div>
            <dt>Workspace run-concurrency bound</dt>
            <dd>{value.max_active_runs}</dd>
          </div>
          <div>
            <dt>Shared source/generated artifact budget per run</dt>
            <dd>{bytes(value.max_artifact_bytes)}</dd>
          </div>
        </dl>
        {collection.data && (
          <CollectionScope collection={collection.data.value} />
        )}
        <p>
          One active run per workflow prevents overlap. An empty collection
          skips the occurrence without reusing the previous file. Accepted runs
          keep an immutable input assignment.
        </p>
        <p>
          This schedule starts runs for the selected workflow version. Email
          delivery, external actions and model access have separate permissions.
        </p>
        <details>
          <summary>Inspect exact integrity scope</summary>
          <dl className="detail-list">
            <div>
              <dt>Execution hash</dt>
              <dd className="delivery-break">{value.execution_hash}</dd>
            </div>
            <div>
              <dt>Collection policy hash</dt>
              <dd className="delivery-break">{value.collection_policy_hash}</dd>
            </div>
            <div>
              <dt>Authorization scope hash</dt>
              <dd className="delivery-break">{value.scope_hash}</dd>
            </div>
          </dl>
        </details>
      </section>
      {reviewPreview && <OccurrencePreview preview={reviewPreview} />}
      {preview.data && !reviewPreview && (
        <p className="field-help danger-text">
          The pinned missed-run policy cannot be reviewed. Refresh this schedule
          before activating it.
        </p>
      )}
      <section className="panel">
        <h2>
          {value.state === "ACTIVE"
            ? "Schedule is active"
            : "Review before activation"}
        </h2>
        {value.state !== "ACTIVE" && (
          <>
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={reviewed === reviewKey}
                disabled={!canActivate || change.isPending}
                onChange={(event) =>
                  setReviewed(event.target.checked ? reviewKey : "")
                }
              />
              <span>
                I authorize this exact published version, collection policy,
                recurrence, timezone and displayed run limits. I understand the
                empty-input, overlap, missed-run and daylight-saving policies.
              </span>
            </label>
            <button
              className="button"
              type="button"
              disabled={
                !canActivate || change.isPending || reviewed !== reviewKey
              }
              onClick={() => change.mutate("activate")}
            >
              {change.isPending && change.variables === "activate"
                ? "Activating…"
                : "Activate reviewed schedule"}
            </button>
          </>
        )}
        <p className="field-help">
          Pausing stops new scheduled run acceptances. It does not cancel runs
          already accepted, and resuming a collection does not activate a
          schedule automatically.
        </p>
        {value.state !== "PAUSED" && (
          <button
            className="button button-secondary"
            type="button"
            disabled={!allowed || change.isPending}
            onClick={() => change.mutate("pause")}
          >
            {change.isPending && change.variables === "pause"
              ? "Pausing…"
              : "Pause schedule"}
          </button>
        )}
      </section>
      <ErrorNotice
        error={occurrences.error}
        onRetry={() => void occurrences.refetch()}
      />
      {occurrences.data && (
        <OccurrenceHistory
          items={occurrences.data}
          collectionId={value.collection_id}
        />
      )}
      <button
        className="button button-secondary"
        type="button"
        disabled={occurrences.isFetching || schedule.isFetching}
        onClick={() => {
          void schedule.refetch();
          void occurrences.refetch();
          void preview.refetch();
        }}
      >
        Refresh schedule and history
      </button>
      {occurrences.hasNextPage && (
        <button
          className="button button-secondary"
          type="button"
          disabled={occurrences.isFetchingNextPage}
          onClick={() => void occurrences.fetchNextPage()}
        >
          Load older occurrences
        </button>
      )}
      <p className="field-help">
        Recent occurrences are shown in pages of up to 100.
      </p>
    </>
  );
}
