import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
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
  standingBoundsValid,
  type DeliverySetup,
  type StandingAuthorization,
} from "./delivery";
import {
  DeliveryProviderSelect,
  DeliverySetupNotice,
  DeliveryTemplatePreview,
  StandingScope,
} from "./DeliveryViews";
import { Empty, ErrorNotice, Loading, PageHeading } from "./ui";

export function WorkflowDeliveryPage() {
  const { workflowId = "" } = useParams();
  return <DeliveryAuthorizations key={workflowId} workflowId={workflowId} />;
}
function DeliveryAuthorizations({ workflowId }: { workflowId: string }) {
  const { workspace, session, capabilities, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const [providerId, setProviderId] = useState("");
  const [days, setDays] = useState(7);
  const [uses, setUses] = useState(5);
  const [daily, setDaily] = useState(3);
  const [consentedScope, setConsentedScope] = useState("");
  const [created, setCreated] = useState(false);
  const identity = useRef<CommandIdentity | null>(null);
  const workflow = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: async () =>
      (await request<Workflow>(`/api/v1/workflows/${workflowId}`)).value,
  });
  useEffect(() => {
    if (workflow.data) setWorkspace(workflow.data.workspace_id);
  }, [workflow.data, setWorkspace]);
  const setup = useQuery({
    queryKey: ["delivery-setup", workflow.data?.workspace_id],
    enabled: !!workflow.data,
    queryFn: async () =>
      (
        await request<DeliverySetup>(
          `/api/v1/workspaces/${workflow.data?.workspace_id}/delivery/policies`,
        )
      ).value,
  });
  const revision = useQuery({
    queryKey: ["revision", workflowId, workflow.data?.published_revision],
    enabled: !!workflow.data?.published_revision,
    queryFn: async () =>
      (
        await request<Revision>(
          `/api/v1/workflows/${workflowId}/revisions/${workflow.data?.published_revision}`,
        )
      ).value,
  });
  const authorizations = useQuery({
    queryKey: ["delivery-standing", workflowId],
    queryFn: async () =>
      (
        await request<StandingAuthorization[]>(
          `/api/v1/workflows/${workflowId}/delivery/standing-authorizations`,
        )
      ).value,
  });
  const provider = setup.data?.providers.find((item) => item.id === providerId);
  const scope = JSON.stringify([
    workflowId,
    revision.data?.revision,
    revision.data?.execution_hash,
    provider?.id,
    provider?.sender_identity_hash,
    provider?.template_version,
    setup.data?.template,
    setup.data?.verified_recipient,
    days,
    uses,
    daily,
  ]);
  const consent = consentedScope === scope;
  const canBuild =
    workspace.id === workflow.data?.workspace_id &&
    ["owner", "admin", "builder"].includes(workspace.role);
  const canCreate = canBuild && workflowMutable(workflow.data);
  const create = useMutation({
    mutationFn: async () => {
      if (
        !canCreate ||
        !capabilities.features.live_email ||
        !setup.data?.enabled ||
        !provider?.available ||
        !revision.data ||
        !consent ||
        !standingBoundsValid(days, uses, daily)
      )
        throw new Error(
          "Review the published version, recipient, processing consent and limits before granting authorization.",
        );
      const payload = {
        provider_id: provider.id,
        revision: revision.data.revision,
        execution_hash: revision.data.execution_hash,
        expires_in_days: days,
        max_uses: uses,
        daily_limit: daily,
        allow_report_link_processing: true,
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workflowId, payload]),
      );
      return mutate<StandingAuthorization>(
        `/api/v1/workflows/${workflowId}/delivery/standing-authorizations`,
        session.csrf_token,
        payload,
        { key: identity.current.key },
      );
    },
    onSuccess: () => {
      setConsentedScope("");
      setCreated(true);
      void authorizations.refetch();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setConsentedScope("");
        void workflow.refetch();
        void revision.refetch();
        void setup.refetch();
      }
    },
  });
  const revoke = useMutation({
    mutationFn: (authorization: StandingAuthorization) =>
      mutate<StandingAuthorization>(
        `/api/v1/delivery/standing-authorizations/${authorization.id}/revoke`,
        session.csrf_token,
        undefined,
        { token: `"${authorization.state_version}"` },
      ),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: ["delivery-standing", workflowId],
      });
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409)
        void authorizations.refetch();
    },
  });
  if (workflow.isPending)
    return <Loading label="Loading workflow delivery authorizations…" />;
  if (workflow.error || !workflow.data)
    return (
      <ErrorNotice
        error={workflow.error}
        onRetry={() => void workflow.refetch()}
      />
    );
  const busy = create.isPending || revoke.isPending;
  return (
    <>
      <Link
        className="text-link breadcrumb"
        to={`/app/workflows/${workflowId}`}
      >
        Back to workflow
      </Link>
      <PageHeading
        eyebrow="STANDING DELIVERY AUTHORIZATION"
        title={`Report notices for ${workflow.data.name}`}
      >
        Authorize a bounded set of future link notices for a specific published
        version. Publishing changes or changing your account address does not
        redirect an existing authorization.
      </PageHeading>
      {workflowArchived(workflow.data) && <ArchivedWorkflowNotice />}
      <ErrorNotice
        error={setup.error || revision.error || create.error || revoke.error}
        onRetry={() => {
          void setup.refetch();
          void revision.refetch();
        }}
      />
      {setup.isPending && <Loading label="Checking approved delivery setup…" />}
      {setup.data && <DeliverySetupNotice setup={setup.data} />}
      {created && (
        <div className="notice notice-success" role="status">
          The standing authorization was saved. It is listed below. It must be
          explicitly selected when preparing a report notice; it does not
          activate a schedule.
        </div>
      )}
      {!workflow.data.published_revision && (
        <Empty title="Publish a workflow version first">
          A standing authorization pins a published revision and its execution
          hash. Save and review your workflow before granting one.
        </Empty>
      )}
      {setup.data?.enabled &&
        capabilities.features.live_email &&
        revision.data && (
          <form
            className="panel planning-form"
            aria-label="Create standing delivery authorization"
            onSubmit={(event) => {
              event.preventDefault();
              create.mutate();
            }}
          >
            <h2>Grant a bounded authorization</h2>
            <fieldset disabled={!canCreate || busy}>
              <legend className="sr-only">
                Authorization scope and limits
              </legend>
              <DeliveryProviderSelect
                providers={setup.data.providers}
                selected={providerId}
                disabled={!canCreate || busy}
                onChange={setProviderId}
              />
              <dl className="detail-list">
                <div>
                  <dt>Published version</dt>
                  <dd>{revision.data.revision}</dd>
                </div>
                <div>
                  <dt>Verified recipient</dt>
                  <dd>{setup.data.verified_recipient}</dd>
                </div>
                {provider && (
                  <>
                    <div>
                      <dt>Sender</dt>
                      <dd>{provider.sender}</dd>
                    </div>
                    <div>
                      <dt>Template</dt>
                      <dd>{provider.template_version}</dd>
                    </div>
                  </>
                )}
              </dl>
              <p>
                Future notices must match this published version, sender and
                verified recipient.
              </p>
              <DeliveryTemplatePreview template={setup.data.template} />
              <div className="settings-row">
                <div>
                  <label htmlFor="authorization-days">
                    Expires after (days)
                  </label>
                  <input
                    id="authorization-days"
                    type="number"
                    min={1}
                    max={30}
                    required
                    value={days}
                    onChange={(event) => setDays(Number(event.target.value))}
                  />
                </div>
                <div>
                  <label htmlFor="authorization-uses">
                    Maximum total notices
                  </label>
                  <input
                    id="authorization-uses"
                    type="number"
                    min={1}
                    max={100}
                    required
                    value={uses}
                    onChange={(event) => setUses(Number(event.target.value))}
                  />
                </div>
                <div>
                  <label htmlFor="authorization-daily">
                    Maximum notices per day
                  </label>
                  <input
                    id="authorization-daily"
                    type="number"
                    min={1}
                    max={20}
                    required
                    value={daily}
                    onChange={(event) => setDaily(Number(event.target.value))}
                  />
                </div>
              </div>
              <p className="field-help">
                Workspace and provider limits may be lower. Revocation blocks
                future dispatch and cannot recall a notice already submitted.
              </p>
              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={consent}
                  disabled={!provider?.available || busy || !canCreate}
                  onChange={(event) =>
                    setConsentedScope(event.target.checked ? scope : "")
                  }
                />
                <span>
                  I authorize {provider?.label ?? "the selected provider"} to
                  process these report notices and private application links for{" "}
                  {setup.data.verified_recipient}, within the displayed scope
                  and limits.
                </span>
              </label>
              <button
                className="button"
                type="submit"
                disabled={
                  !canCreate ||
                  busy ||
                  !provider?.available ||
                  !consent ||
                  !standingBoundsValid(days, uses, daily)
                }
              >
                {create.isPending
                  ? "Saving authorization…"
                  : "Grant standing authorization"}
              </button>
            </fieldset>
            <details>
              <summary>Inspect the exact pinned execution</summary>
              <p className="delivery-break">{revision.data.execution_hash}</p>
            </details>
          </form>
        )}
      <ErrorNotice
        error={authorizations.error}
        onRetry={() => void authorizations.refetch()}
      />
      <section className="panel">
        <p className="eyebrow">SAVED AUTHORIZATIONS</p>
        <h2>Existing scopes</h2>
        {authorizations.isPending ? (
          <Loading label="Loading saved authorizations…" />
        ) : authorizations.data?.length ? (
          authorizations.data.map((authorization) => (
            <article className="delivery-authorization" key={authorization.id}>
              <StandingScope authorization={authorization} />
              {!authorization.revoked_at && (
                <button
                  className="button button-secondary"
                  type="button"
                  disabled={!canBuild || busy}
                  onClick={() => revoke.mutate(authorization)}
                >
                  {revoke.isPending && revoke.variables?.id === authorization.id
                    ? "Revoking…"
                    : "Revoke authorization"}
                </button>
              )}
            </article>
          ))
        ) : (
          <p className="muted">
            No standing authorization has been granted. Ordinary delivery
            requests still require their own exact-payload approval.
          </p>
        )}
      </section>
    </>
  );
}
