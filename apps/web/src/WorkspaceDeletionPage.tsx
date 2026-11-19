import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type Session,
  type Workspace,
} from "./api";
import {
  deletionCanRequest,
  deletionPending,
  deletionReviewKey,
  type WorkspaceDeletion,
  type WorkspaceDeletionPlan,
  type WorkspaceDeletionRequest,
} from "./workspaceDeletion";
import {
  DeletionConsequences,
  DeletionPlanSummary,
  DeletionStatusSummary,
} from "./WorkspaceDeletionViews";
import {
  AppFooter,
  Brand,
  Empty,
  ErrorNotice,
  Loading,
  PageHeading,
} from "./ui";
export function WorkspaceDeletionPage() {
  const { workspaceId = "" } = useParams();
  return (
    <WorkspaceDeletionDetails key={workspaceId} workspaceId={workspaceId} />
  );
}
function WorkspaceDeletionDetails({ workspaceId }: { workspaceId: string }) {
  const client = useQueryClient();
  const [confirmation, setConfirmation] = useState("");
  const [reviewed, setReviewed] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const session = useQuery({
    queryKey: ["session"],
    queryFn: async () => (await request<Session>("/api/v1/auth/session")).value,
  });
  const status = useQuery({
    queryKey: ["workspace-deletion", workspaceId],
    enabled: !!session.data,
    queryFn: () =>
      request<WorkspaceDeletion | null>(
        `/api/v1/workspaces/${workspaceId}/deletion`,
      ),
    refetchInterval: (query) =>
      deletionPending(query.state.data?.value) ? 10000 : false,
  });
  const plan = useQuery({
    queryKey: ["workspace-deletion-plan", workspaceId],
    enabled: !!session.data && status.isSuccess && status.data.value === null,
    queryFn: () =>
      request<WorkspaceDeletionPlan>(
        `/api/v1/workspaces/${workspaceId}/deletion-plan`,
      ),
  });
  const reviewKey = plan.data
    ? deletionReviewKey(plan.data.value, plan.data.etag)
    : "";
  useEffect(() => {
    setConfirmation("");
    setReviewed("");
  }, [reviewKey, workspaceId]);
  const workspaces = client.getQueryData<Workspace[]>([
    "workspaces",
    session.data?.user_id,
  ]);
  const workspaceName =
    plan.data?.value.workspace_name ||
    workspaces?.find((value) => value.id === workspaceId)?.name;
  const submit = useMutation({
    mutationFn: async () => {
      if (
        !session.data ||
        !plan.data ||
        !status.isSuccess ||
        !deletionCanRequest(
          plan.data.value,
          plan.data.etag,
          status.data.value,
          confirmation,
          reviewed,
        )
      )
        throw new Error(
          "Review the current owner-authorized plan, acknowledge its consequences and type DELETE exactly.",
        );
      const payload: WorkspaceDeletionRequest = {
        plan_hash: plan.data.value.plan_hash,
        confirmation: "DELETE",
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspaceId, plan.data.etag, payload]),
      );
      return mutate<WorkspaceDeletion>(
        `/api/v1/workspaces/${workspaceId}/deletion`,
        session.data.csrf_token,
        payload,
        { token: plan.data.etag!, key: identity.current.key },
      );
    },
    onSuccess: (result) => {
      setConfirmation("");
      setReviewed("");
      client.setQueryData(["workspace-deletion", workspaceId], result);
      void client.invalidateQueries({ queryKey: ["workspaces"] });
      void client.invalidateQueries({
        queryKey: ["workspace-deletion-plan", workspaceId],
      });
    },
    onError: (error) => {
      void status.refetch();
      if (error instanceof ApiError && error.status === 409) {
        setConfirmation("");
        setReviewed("");
        void plan.refetch();
      }
    },
  });
  const forbidden =
    (status.error instanceof ApiError && status.error.status === 403) ||
    (status.data?.value === null &&
      plan.error instanceof ApiError &&
      plan.error.status === 403);
  const returnPath = `/app/workspaces/${workspaceId}/deletion`;
  let body;
  if (session.error instanceof ApiError && session.error.status === 401)
    body = (
      <Empty
        title="Sign in to review workspace deletion"
        action={
          <a
            className="button"
            href={`/api/v1/auth/login?return_to=${encodeURIComponent(returnPath)}`}
          >
            Sign in
          </a>
        }
      >
        Only the workspace owner can request or review this operation.
      </Empty>
    );
  else if (session.isPending || (session.data && status.isPending))
    body = (
      <Loading label="Loading owner-authorized workspace deletion status…" />
    );
  else if (forbidden)
    body = (
      <Empty title="Workspace owner access is required">
        Only the owner can review this deletion plan or request. This page
        provides no account or workspace ownership changes.
      </Empty>
    );
  else if (session.error || status.error)
    body = (
      <ErrorNotice
        error={session.error || status.error}
        onRetry={() => {
          void session.refetch();
          void status.refetch();
        }}
      />
    );
  else if (status.data?.value)
    body = (
      <>
        <PageHeading
          eyebrow="RETAINED DELETION STATUS"
          title={
            workspaceName
              ? `${workspaceName}: deletion request`
              : "Workspace deletion request"
          }
          action={
            <button
              className="button button-secondary"
              type="button"
              disabled={status.isFetching}
              onClick={() => void status.refetch()}
            >
              Refresh status
            </button>
          }
        >
          This status remains addressable by workspace reference and does not
          depend on workflow or file access.
        </PageHeading>
        <DeletionStatusSummary status={status.data.value} />
      </>
    );
  else if (plan.isPending)
    body = <Loading label="Loading the deletion plan…" />;
  else if (plan.error || !plan.data)
    body = (
      <ErrorNotice error={plan.error} onRetry={() => void plan.refetch()} />
    );
  else {
    const value = plan.data.value;
    const allowed = deletionCanRequest(
      value,
      plan.data.etag,
      null,
      confirmation,
      reviewed,
    );
    body = (
      <>
        <PageHeading
          eyebrow="OWNER WORKSPACE SETTINGS"
          title={
            workspaceName
              ? `Deletion review for ${workspaceName}`
              : "Workspace deletion review"
          }
          action={
            <button
              className="button button-secondary"
              type="button"
              disabled={plan.isFetching || submit.isPending}
              onClick={() => void plan.refetch()}
            >
              Refresh deletion plan
            </button>
          }
        >
          Confirm the target workspace and the exact observed plan before
          requesting its deletion fence.
        </PageHeading>
        <p className="field-help">
          No deletion request is currently recorded for this workspace.
        </p>
        <DeletionConsequences />
        <DeletionPlanSummary plan={value} />
        {!value.request_enabled && (
          <div className="notice notice-warning" role="status">
            <div>
              <strong>Deletion requests are disabled</strong>
              <p>
                The owner can inspect the plan and retained status. Operator
                setup is required before a request can be accepted.
              </p>
            </div>
          </div>
        )}
        <form
          className="panel planning-form"
          aria-label="Request workspace deletion fence"
          onSubmit={(event) => {
            event.preventDefault();
            submit.mutate();
          }}
        >
          <h2>Confirm the reviewed workspace fence</h2>
          <fieldset
            disabled={
              !value.request_enabled ||
              value.lifecycle_state !== "ACTIVE" ||
              submit.isPending ||
              plan.isFetching
            }
          >
            <legend className="sr-only">
              Explicit irreversible deletion intent
            </legend>
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={reviewed === reviewKey}
                onChange={(event) =>
                  setReviewed(event.target.checked ? reviewKey : "")
                }
              />
              <span>
                I reviewed this target workspace, observed record and
                active-work counts, uncertain external effects,
                signed-URL/worker bounds and backup notice. I understand that
                this fence has no undo or resume control in this application and
                does not itself prove erasure.
              </span>
            </label>
            <label htmlFor="workspace-delete-confirmation">
              Type DELETE exactly to confirm this intent
            </label>
            <input
              id="workspace-delete-confirmation"
              autoComplete="off"
              spellCheck={false}
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
              placeholder="DELETE"
              required
            />
            <button
              className="button button-danger"
              type="submit"
              disabled={!allowed || submit.isPending || plan.isFetching}
            >
              {submit.isPending
                ? "Requesting workspace fence…"
                : "Request deletion and fence workspace"}
            </button>
          </fieldset>
          <ErrorNotice error={submit.error} />
        </form>
      </>
    );
  }
  return (
    <div className="app-content standalone-page">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="topbar">
        <Link className="text-link" to="/app/workflows">
          <Brand />
        </Link>
        <Link className="text-link" to="/app/workflows">
          Back to workspaces
        </Link>
      </header>
      <main id="main" tabIndex={-1} className="main-content">
        {body}
      </main>
      <AppFooter />
    </div>
  );
}
