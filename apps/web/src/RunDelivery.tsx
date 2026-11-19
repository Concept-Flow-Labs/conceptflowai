import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type Run,
} from "./api";
import {
  deliveryPolling,
  standingMatches,
  type Delivery,
  type DeliverySetup,
  type StandingAuthorization,
} from "./delivery";
import {
  DeliveryHistory,
  DeliveryProviderSelect,
  DeliverySetupNotice,
} from "./DeliveryViews";
import { ErrorNotice, Loading } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function RunDelivery({
  run,
  artifactId,
}: {
  run: Run;
  artifactId: string;
}) {
  const { session, workspace, capabilities } = useWorkspace();
  const client = useQueryClient();
  const navigate = useNavigate();
  const captureCompletion = useCommandScope(workspace.id);
  const [providerId, setProviderId] = useState("");
  const [standingId, setStandingId] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const setup = useQuery({
    queryKey: ["delivery-setup", run.workspace_id],
    queryFn: async () =>
      (
        await request<DeliverySetup>(
          `/api/v1/workspaces/${run.workspace_id}/delivery/policies`,
        )
      ).value,
  });
  const history = useQuery({
    queryKey: ["deliveries", run.id],
    queryFn: async () =>
      (await request<Delivery[]>(`/api/v1/runs/${run.id}/deliveries`)).value,
    refetchInterval: (query) =>
      query.state.data?.some((item) => deliveryPolling(item)) ? 2000 : false,
  });
  const standing = useQuery({
    queryKey: ["delivery-standing", run.workflow_id],
    queryFn: async () =>
      (
        await request<StandingAuthorization[]>(
          `/api/v1/workflows/${run.workflow_id}/delivery/standing-authorizations`,
        )
      ).value,
  });
  const provider = setup.data?.providers.find((item) => item.id === providerId);
  const authorizations = provider
    ? (standing.data?.filter((item) =>
        standingMatches(
          item,
          run,
          provider,
          setup.data?.verified_recipient ?? null,
        ),
      ) ?? [])
    : [];
  const selectedStanding = authorizations.find(
    (item) => item.id === standingId,
  );
  const canSend =
    workspace.id === run.workspace_id &&
    ["owner", "admin", "builder", "operator"].includes(workspace.role);
  const prepare = useMutation({
    mutationFn: async () => {
      if (
        run.state !== "SUCCEEDED" ||
        !capabilities.features.live_email ||
        !setup.data?.enabled ||
        !provider?.available ||
        !canSend ||
        (standingId && !selectedStanding)
      )
        throw new Error(
          "Review delivery setup and the selected approval policy before continuing.",
        );
      const isCurrent = captureCompletion();
      const payload = {
        provider_id: provider.id,
        artifact_id: artifactId,
        standing_authorization_id: selectedStanding?.id ?? null,
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([run.id, payload]),
      );
      const delivery = (
        await mutate<Delivery>(
          `/api/v1/runs/${run.id}/deliveries`,
          session.csrf_token,
          payload,
          { key: identity.current.key },
        )
      ).value;
      return { delivery, isCurrent };
    },
    onSuccess: ({ delivery, isCurrent }) => {
      void client.invalidateQueries({ queryKey: ["deliveries", run.id] });
      if (isCurrent()) navigate(`/app/deliveries/${delivery.id}`);
    },
  });
  return (
    <>
      <section className="panel" aria-labelledby="run-delivery-heading">
        <p className="eyebrow">OPTIONAL REPORT NOTICE</p>
        <h2 id="run-delivery-heading">Email a private report link</h2>
        <p>
          Report generation is complete. Email delivery has its own approval and
          status; it does not change the run result.
        </p>
        {setup.isPending && (
          <Loading label="Checking verified email delivery setup…" />
        )}
        <ErrorNotice
          error={setup.error || prepare.error}
          onRetry={() => void setup.refetch()}
        />
        {setup.data && <DeliverySetupNotice setup={setup.data} />}
        {setup.data?.enabled && capabilities.features.live_email && (
          <form
            className="planning-form"
            onSubmit={(event) => {
              event.preventDefault();
              prepare.mutate();
            }}
            aria-label="Prepare report delivery"
          >
            <fieldset disabled={prepare.isPending || !canSend}>
              <legend className="sr-only">Prepare a report notice</legend>
              <DeliveryProviderSelect
                providers={setup.data.providers}
                selected={providerId}
                disabled={prepare.isPending || !canSend}
                onChange={(id) => {
                  setProviderId(id);
                  setStandingId("");
                }}
              />
              <label htmlFor="delivery-approval-policy">
                Approval for this report
              </label>
              <select
                id="delivery-approval-policy"
                value={standingId}
                onChange={(event) => setStandingId(event.target.value)}
              >
                <option value="">
                  Review this exact message before sending
                </option>
                {authorizations.map((item) => (
                  <option key={item.id} value={item.id}>
                    Standing authorization · version {item.revision} ·{" "}
                    {item.max_uses - item.used_count} uses remaining
                  </option>
                ))}
              </select>
              {selectedStanding && (
                <p className="notice notice-warning">
                  You selected an existing authorization for{" "}
                  {selectedStanding.recipient}. Preparing this request may
                  submit it without another approval, within that
                  authorization's pinned scope and limits.
                </p>
              )}
              <button
                className="button"
                type="submit"
                disabled={
                  prepare.isPending ||
                  !canSend ||
                  !provider?.available ||
                  (!!standingId && !selectedStanding)
                }
              >
                {prepare.isPending
                  ? "Preparing…"
                  : selectedStanding
                    ? "Prepare using standing authorization"
                    : "Send report · review message"}
              </button>
            </fieldset>
          </form>
        )}
        {!capabilities.features.live_email && setup.data?.enabled && (
          <p className="field-help">
            Live email is disabled for this deployment.
          </p>
        )}
        <Link
          className="text-link"
          to={`/app/workflows/${run.workflow_id}/delivery`}
        >
          Manage standing delivery authorizations
        </Link>
      </section>
      <ErrorNotice
        error={history.error}
        onRetry={() => void history.refetch()}
      />
      {history.data && <DeliveryHistory deliveries={history.data} />}
    </>
  );
}
