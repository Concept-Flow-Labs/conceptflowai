import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { useWorkspace } from "./App";
import { ApiError, request, type CommandIdentity } from "./api";
import { ErrorNotice, shortDate, Status } from "./ui";
import { useCommandScope } from "./useCommandScope";
import {
  canManageWorkflowLifecycle,
  canDeleteWorkflow,
  deleteWorkflow,
  transitionWorkflow,
  workflowArchived,
  workflowLifecycleChanged,
  workflowLifecycleIdentity,
  workflowMutable,
  workflowOwnerLabel,
  type WorkflowDeletionReceipt,
  type WorkflowLibraryItem,
  type WorkflowState,
} from "./workflowLifecycle";

interface CapturedTransition {
  workflow: WorkflowState;
  action: "archive" | "unarchive";
  identity: CommandIdentity | null;
}

export function ArchivedWorkflowNotice() {
  return (
    <div className="notice notice-warning" role="status">
      <div>
        <strong>This workflow is archived</strong>
        <p>
          Its saved definition is read-only and new runs are blocked. Existing
          runs can finish, and run history is retained. Restore the workflow
          from <strong>Workflow details</strong> in the editor.
        </p>
        <p>
          Restoring leaves its schedules paused until explicitly reactivated.
        </p>
      </div>
    </div>
  );
}

function refreshWorkflowLists(client: QueryClient, workspaceId: string) {
  return Promise.all([
    ...[
      "library",
      "schedule-workflows",
      "schedules",
      "workflow-picker",
      "planning-history",
    ].map((key) => client.invalidateQueries({ queryKey: [key, workspaceId] })),
    client.invalidateQueries({ queryKey: ["schedule"] }),
  ]);
}

export function WorkflowEditorDetails({
  workflow,
  busy,
  fullscreen,
  children,
}: {
  workflow: WorkflowState;
  busy: boolean;
  fullscreen: boolean;
  children?: ReactNode;
}) {
  const { workspace, session } = useWorkspace();
  const headingId = useId();
  if (
    fullscreen &&
    (workspace.id !== workflow.workspace_id ||
      !canManageWorkflowLifecycle(workspace.role))
  )
    return null;
  return (
    <section className="panel draft-details" aria-labelledby={headingId}>
      <div className="draft-details-heading">
        <h2 id={headingId}>
          {fullscreen ? "Workflow actions" : "Workflow details"}
        </h2>
        <EditorActions
          key={`${workspace.id}:${session.user_id}:${workflow.id}`}
          workflow={workflow}
          busy={busy}
        />
      </div>
      {children}
    </section>
  );
}

function EditorActions({
  workflow,
  busy,
}: {
  workflow: WorkflowState;
  busy: boolean;
}) {
  const { workspace, session } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const captureCompletion = useCommandScope(workspace.id);
  const generation = useRef(0);
  const lifecycleButton = useRef<HTMLButtonElement>(null);
  const command = useRef<CapturedTransition | null>(null);
  const [review, setReview] = useState<CapturedTransition | null>(null);
  const [deleteReview, setDeleteReview] = useState<WorkflowState | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [completed, setCompleted] = useState<"ACTIVE" | "ARCHIVED" | null>(
    null,
  );
  const metadata = useQuery({
    queryKey: ["workflow", workflow.id],
    queryFn: async () =>
      (await request<WorkflowState>(`/api/v1/workflows/${workflow.id}`)).value,
  });
  const latest = metadata.data ?? workflow;
  const allowed =
    workspace.id === latest.workspace_id &&
    canManageWorkflowLifecycle(workspace.role);
  const hasState = workflowMutable(latest) || workflowArchived(latest);
  const canDelete = canDeleteWorkflow(
    workspace.role,
    latest.owner_user_id,
    session.user_id,
  );
  const deletion = useMutation({
    mutationFn: async (selected: WorkflowState) => {
      const isCurrent = captureCompletion();
      await deleteWorkflow(selected, session.csrf_token);
      return { selected, isCurrent };
    },
    onSuccess: async ({ selected, isCurrent }) => {
      const libraryKey = ["library", selected.workspace_id];
      await client.cancelQueries({ queryKey: libraryKey });
      client.setQueriesData<InfiniteData<WorkflowLibraryItem[]>>(
        { queryKey: libraryKey },
        (cached) =>
          cached && {
            ...cached,
            pages: cached.pages.map((page) =>
              page.filter((item) => item.id !== selected.id),
            ),
          },
      );
      for (const key of [
        "workflow",
        "draft",
        "validation",
        "revisions",
        "revision",
        "runs",
      ]) {
        client.removeQueries({ queryKey: [key, selected.id] });
      }
      if (isCurrent()) {
        const receipt: WorkflowDeletionReceipt = {
          workspaceId: selected.workspace_id,
          actorId: session.user_id,
          name: selected.name,
        };
        navigate(
          workflowArchived(selected)
            ? "/app/workflows?state=archived"
            : "/app/workflows",
          {
            replace: true,
            state: { deletedWorkflow: receipt },
          },
        );
      }
      await refreshWorkflowLists(client, selected.workspace_id);
    },
  });
  const deleteReviewStale =
    deletion.error instanceof ApiError &&
    ([404, 409, 428].includes(deletion.error.status) ||
      deletion.error.code === "WORKFLOW_DELETE_TOKEN_INVALID");
  const actionDisabled = busy || pending || metadata.isError;

  function closeLifecycleReview() {
    setReview(null);
    requestAnimationFrame(() => lifecycleButton.current?.focus());
  }
  function reset() {
    generation.current += 1;
    command.current = null;
    closeLifecycleReview();
    setError(null);
    setCompleted(null);
  }
  function openReview() {
    if (
      actionDisabled ||
      !allowed ||
      !hasState ||
      !latest.lifecycle_etag ||
      metadata.isError
    )
      return;
    generation.current += 1;
    command.current = null;
    setError(null);
    setCompleted(null);
    setReview({
      workflow: latest,
      action: workflowArchived(latest) ? "unarchive" : "archive",
      identity: null,
    });
  }
  async function submit() {
    if (!allowed || busy || pending || !review) return;
    if (!command.current) {
      command.current = {
        ...review,
        identity: workflowLifecycleIdentity(
          null,
          session.user_id,
          review.workflow.id,
          review.action,
          review.workflow.lifecycle_etag,
        ),
      };
    }
    const selected = command.current;
    if (!selected.identity) return;
    const scope = captureCompletion();
    const selectedGeneration = generation.current;
    const current = () => scope() && selectedGeneration === generation.current;
    setPending(true);
    setError(null);
    try {
      await transitionWorkflow(
        selected.workflow.id,
        selected.action,
        session.csrf_token,
        selected.workflow.lifecycle_etag,
        selected.identity.key,
      );
      if (!current()) return;
      await Promise.all([
        refreshWorkflowLists(client, workspace.id),
        client.invalidateQueries({
          queryKey: ["workflow", selected.workflow.id],
        }),
      ]);
      if (!current()) return;
      // A replay acknowledges the original command. Fetch current metadata
      // instead of treating an old archive/restore acknowledgement as authority.
      const currentWorkflow = await client.fetchQuery({
        queryKey: ["workflow", selected.workflow.id],
        queryFn: async () =>
          (
            await request<WorkflowState>(
              `/api/v1/workflows/${selected.workflow.id}`,
            )
          ).value,
        staleTime: 0,
      });
      if (!current()) return;
      command.current = null;
      closeLifecycleReview();
      setCompleted(currentWorkflow.lifecycle_state);
    } catch (failure) {
      if (current()) {
        setError(failure);
        if (workflowLifecycleChanged(failure)) {
          command.current = null;
          closeLifecycleReview();
          await Promise.all([
            client.invalidateQueries({ queryKey: ["library", workspace.id] }),
            client.invalidateQueries({ queryKey: ["workflow", workflow.id] }),
          ]);
        }
      }
    } finally {
      if (current()) setPending(false);
    }
  }
  if (!allowed || !hasState) return null;
  return (
    <div className="workflow-lifecycle">
      <ErrorNotice
        error={error || metadata.error}
        onRetry={() => void metadata.refetch()}
      />
      {completed && (
        <p className="field-help" role="status">
          {completed === "ARCHIVED"
            ? "State change confirmed. The workflow is currently archived."
            : "State change confirmed. The workflow is currently active. Restoring does not reactivate schedules."}
        </p>
      )}
      {review ? (
        <LifecycleReview
          workflowName={review.workflow.name}
          action={review.action}
          pending={pending}
          confirmDisabled={busy}
          retry={command.current !== null}
          onConfirm={() => void submit()}
          onCancel={reset}
        />
      ) : (
        <div className="button-row">
          <button
            ref={lifecycleButton}
            type="button"
            className="button button-small button-secondary"
            disabled={
              actionDisabled || !latest.lifecycle_etag || !!deleteReview
            }
            onClick={openReview}
          >
            {workflowArchived(latest) ? "Restore workflow" : "Archive workflow"}
          </button>
          {canDelete && (
            <button
              type="button"
              className="button button-small button-danger"
              disabled={
                actionDisabled || metadata.isFetching || !latest.deletion_etag
              }
              aria-haspopup="dialog"
              onClick={() => {
                deletion.reset();
                setDeleteReview(latest);
              }}
            >
              Delete workflow
            </button>
          )}
        </div>
      )}
      {deleteReview && canDelete && (
        <WorkflowDeleteDialog
          workflow={deleteReview}
          error={deletion.error}
          pending={deletion.isPending}
          refreshRequired={deleteReviewStale}
          onConfirm={() => deletion.mutate(deleteReview)}
          onClose={() => {
            setDeleteReview(null);
            if (deleteReviewStale) void metadata.refetch();
          }}
        />
      )}
      {command.current && !!error && (
        <p className="field-help" role="status">
          The change may already have been saved. Retry sends the same reviewed
          action, state token and request key. Check the refreshed library
          before starting another review.
        </p>
      )}
    </div>
  );
}

export function LifecycleReview({
  workflowName,
  action,
  pending,
  confirmDisabled = false,
  retry,
  onConfirm,
  onCancel,
}: {
  workflowName: string;
  action: "archive" | "unarchive";
  pending: boolean;
  confirmDisabled?: boolean;
  retry: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const restoring = action === "unarchive";
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return (
    <section
      className="lifecycle-review"
      aria-label={`Review workflow state change for ${workflowName}`}
    >
      <h3 tabIndex={-1} ref={heading}>
        {restoring ? "Restore" : "Archive"} {workflowName}?
      </h3>
      <p>
        {restoring
          ? "The workflow becomes editable and can accept new manual runs. Its schedules stay paused and require separate review and activation."
          : "Stop future schedules and make this workflow read-only. New runs are blocked; existing runs continue and history is retained."}
      </p>
      <div className="heading-actions">
        <button
          type="button"
          className="button button-small"
          disabled={pending || confirmDisabled}
          onClick={onConfirm}
        >
          {pending
            ? "Saving state…"
            : retry
              ? "Retry state change"
              : restoring
                ? "Restore workflow"
                : "Archive workflow"}
        </button>
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={pending}
          onClick={onCancel}
        >
          {retry ? "Start another review" : "Cancel"}
        </button>
      </div>
    </section>
  );
}

export function WorkflowLibraryCard({
  workflow,
  actorId,
  workspaceRole,
  draftSection = false,
}: {
  workflow: WorkflowLibraryItem;
  actorId: string;
  workspaceRole: string;
  draftSection?: boolean;
}) {
  const archived = workflowArchived(workflow);
  const canOpenEditor = canManageWorkflowLifecycle(workspaceRole);
  return (
    <article className="workflow-card library-card">
      <div className="card-top">
        <span className="workflow-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24">
            <path d="M4 4h6v6H4zM14 14h6v6h-6zM10 7h7v7M7 10v7h7" />
          </svg>
        </span>
        <Status
          state={
            archived
              ? "ARCHIVED"
              : workflow.published_revision && !draftSection
                ? "PUBLISHED"
                : "DRAFT"
          }
        />
      </div>
      <h3>
        <Link to={`/app/workflows/${workflow.id}`}>{workflow.name}</Link>
      </h3>
      <p>{workflow.description || "A saved workflow in your workspace."}</p>
      <dl className="library-summary">
        <div>
          <dt>Owner</dt>
          <dd>{workflowOwnerLabel(workflow.owner_user_id, actorId)}</dd>
        </div>
        <div>
          <dt>Your last run</dt>
          <dd>
            {workflow.your_last_run ? (
              <Link to={`/app/runs/${workflow.your_last_run.id}`}>
                <Status state={workflow.your_last_run.state} /> · Version{" "}
                {workflow.your_last_run.revision} ·{" "}
                {shortDate(workflow.your_last_run.created_at)}
              </Link>
            ) : (
              "No runs by you"
            )}
          </dd>
        </div>
        <div>
          <dt>Your active schedules</dt>
          <dd>{workflow.your_active_schedule_count}</dd>
        </div>
      </dl>
      <div className="card-bottom">
        <span>
          {workflow.published_revision && !draftSection
            ? `Version ${workflow.published_revision}`
            : "Unpublished draft"}
        </span>
        <span>Updated {shortDate(workflow.updated_at)}</span>
      </div>
      {canOpenEditor && (
        <div className="button-row">
          <Link
            className={`button button-small${archived ? " button-secondary" : ""}`}
            to={`/app/workflows/${workflow.id}/build`}
            aria-label={`${archived ? "Open archived draft" : "Edit draft"} for ${workflow.name}`}
          >
            {archived ? "Open archived draft" : "Edit draft"}
          </Link>
        </div>
      )}
    </article>
  );
}

export function WorkflowDeleteDialog({
  workflow,
  pending,
  error,
  refreshRequired,
  onConfirm,
  onClose,
}: {
  workflow: WorkflowState;
  pending: boolean;
  error: unknown;
  refreshRequired: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const headingId = useId();
  const descriptionId = useId();
  useEffect(() => {
    const current = dialog.current;
    current?.showModal();
    return () => current?.close();
  }, []);
  function closeReview() {
    dialog.current?.close();
    onClose();
  }

  return (
    <dialog
      ref={dialog}
      className="panel workflow-delete-dialog"
      aria-labelledby={headingId}
      aria-describedby={descriptionId}
      onCancel={(event) => {
        event.preventDefault();
        if (!pending) closeReview();
      }}
    >
      <h2 id={headingId}>Delete workflow?</h2>
      <div id={descriptionId}>
        <p>
          <strong>{workflow.name}</strong> and its saved draft will be removed
          from the library. You can’t undo this action.
        </p>
        {workflow.published_revision !== null && (
          <p>
            Schedules and triggers will stop starting runs. Accepted runs can
            finish, and existing run links and results remain available.
          </p>
        )}
      </div>
      <ErrorNotice error={error} />
      <div className="button-row">
        <button
          className="button button-secondary"
          type="button"
          autoFocus
          disabled={pending}
          onClick={closeReview}
        >
          {refreshRequired ? "Close and refresh" : "Cancel"}
        </button>
        <button
          className="button button-danger"
          type="button"
          disabled={pending || refreshRequired}
          onClick={onConfirm}
        >
          {pending ? "Deleting…" : "Delete permanently"}
        </button>
      </div>
    </dialog>
  );
}
