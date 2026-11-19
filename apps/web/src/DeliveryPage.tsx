import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
} from "./api";
import {
  deliveryPolling,
  deliveryCanReconcile,
  reconciliationEvidence,
  deliveryCanApprove,
  deliveryCanCancel,
  deliveryCanRetry,
  type Delivery,
  type DeliveryAttempt,
  type DeliveryEvent,
} from "./delivery";
import { DeliveryOutcome, DeliveryPayloadPreview } from "./DeliveryViews";
import { ErrorNotice, Loading, PageHeading, shortDate } from "./ui";

type Action = "approve" | "deny" | "cancel" | "reconcile" | "retry";
export function DeliveryPage() {
  const { deliveryId = "" } = useParams();
  return <DeliveryDetail key={deliveryId} deliveryId={deliveryId} />;
}
function DeliveryDetail({ deliveryId }: { deliveryId: string }) {
  const { workspace, session, capabilities, setWorkspace } = useWorkspace();
  const client = useQueryClient();
  const [reviewed, setReviewed] = useState("");
  const decisionIdentity = useRef<CommandIdentity | null>(null);
  const retryIdentity = useRef<CommandIdentity | null>(null);
  const delivery = useQuery({
    queryKey: ["delivery", deliveryId],
    queryFn: () => request<Delivery>(`/api/v1/deliveries/${deliveryId}`),
    refetchInterval: (query) =>
      query.state.data && deliveryPolling(query.state.data.value)
        ? 1500
        : false,
  });
  const events = useQuery({
    queryKey: ["delivery-events", deliveryId],
    queryFn: async () =>
      (
        await request<DeliveryEvent[]>(
          `/api/v1/deliveries/${deliveryId}/events`,
        )
      ).value,
    refetchInterval:
      delivery.data && deliveryPolling(delivery.data.value) ? 2000 : false,
  });
  const attempts = useQuery({
    queryKey: ["delivery-attempts", deliveryId],
    queryFn: async () =>
      (
        await request<DeliveryAttempt[]>(
          `/api/v1/deliveries/${deliveryId}/attempts`,
        )
      ).value,
    refetchInterval:
      delivery.data && deliveryPolling(delivery.data.value) ? 2000 : false,
  });
  useEffect(() => {
    if (delivery.data) setWorkspace(delivery.data.value.workspace_id);
  }, [delivery.data, setWorkspace]);
  useEffect(() => {
    if (delivery.data?.value.state_version) {
      void client.invalidateQueries({
        queryKey: ["delivery-events", deliveryId],
      });
      void client.invalidateQueries({
        queryKey: ["delivery-attempts", deliveryId],
      });
    }
  }, [delivery.data?.value.state_version, deliveryId, client]);
  const reviewScope = JSON.stringify([
    deliveryId,
    delivery.data?.value.payload_hash,
    delivery.data?.etag,
  ]);
  const command = useMutation({
    mutationFn: async (action: Action) => {
      const saved = delivery.data;
      if (!saved?.etag)
        throw new Error("Refresh the delivery before making a decision.");
      const value = saved.value;
      if (action === "approve" || action === "deny") {
        if (
          value.state !== "AWAITING_APPROVAL" ||
          (action === "approve" &&
            (!deliveryCanApprove(value) || reviewed !== reviewScope))
        )
          throw new Error(
            "Review the current exact message before approving it.",
          );
        const payload = { decision: action, payload_hash: value.payload_hash };
        decisionIdentity.current = commandIdentity(
          decisionIdentity.current,
          JSON.stringify([deliveryId, payload]),
        );
        return mutate<Delivery>(
          `/api/v1/deliveries/${deliveryId}/decision`,
          session.csrf_token,
          payload,
          { token: saved.etag, key: decisionIdentity.current.key },
        );
      }
      if (
        (action === "cancel" && !deliveryCanCancel(value)) ||
        (action === "retry" && !deliveryCanRetry(value)) ||
        (action === "reconcile" && !deliveryCanReconcile(value))
      )
        throw new Error(
          "This action is unavailable for the current delivery state.",
        );
      if (action === "retry")
        retryIdentity.current = commandIdentity(
          retryIdentity.current,
          JSON.stringify([deliveryId, value.state_version]),
        );
      return mutate<Delivery>(
        `/api/v1/deliveries/${deliveryId}/${action}`,
        session.csrf_token,
        undefined,
        {
          token: saved.etag,
          ...(action === "retry" ? { key: retryIdentity.current!.key } : {}),
        },
      );
    },
    onSuccess: (result) => {
      client.setQueryData(["delivery", deliveryId], result);
      void Promise.all([
        client.invalidateQueries({
          queryKey: ["deliveries", result.value.run_id],
        }),
        client.invalidateQueries({ queryKey: ["delivery-events", deliveryId] }),
        client.invalidateQueries({
          queryKey: ["delivery-attempts", deliveryId],
        }),
        client.invalidateQueries({
          queryKey: ["delivery-standing", result.value.workflow_id],
        }),
      ]);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setReviewed("");
        void delivery.refetch();
      }
    },
  });
  if (delivery.isPending)
    return <Loading label="Loading the delivery review…" />;
  if (delivery.error || !delivery.data)
    return (
      <ErrorNotice
        error={delivery.error}
        onRetry={() => void delivery.refetch()}
      />
    );
  const value = delivery.data.value;
  const canSend =
    workspace.id === value.workspace_id &&
    ["owner", "admin", "builder", "operator"].includes(workspace.role);
  const busy = command.isPending;
  return (
    <>
      <Link className="text-link breadcrumb" to={`/app/runs/${value.run_id}`}>
        Back to the report run
      </Link>
      <PageHeading
        eyebrow={`REPORT DELIVERY · VERSION ${value.revision}`}
        title="Review and track the report notice"
        action={
          <button
            className="button button-secondary"
            type="button"
            disabled={delivery.isFetching}
            onClick={() => {
              void delivery.refetch();
              void events.refetch();
              void attempts.refetch();
            }}
          >
            Refresh delivery status
          </button>
        }
      >
        This is a separate delivery request for a completed private report.
        Approval applies only to this exact message and recipient.
      </PageHeading>
      <ErrorNotice
        error={command.error}
        onRetry={() => void delivery.refetch()}
      />
      <DeliveryOutcome delivery={value} />
      <DeliveryPayloadPreview payload={value.payload} runId={value.run_id} />
      {value.state === "AWAITING_APPROVAL" && (
        <section className="panel">
          <h2>Decide on this exact message</h2>
          <p>
            Approval expires {shortDate(value.approval_expires_at)}. The
            selected provider will process the recipient, message text and
            authenticated application link.
          </p>
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={reviewed === reviewScope}
              disabled={
                busy ||
                !canSend ||
                !deliveryCanApprove(value) ||
                !capabilities.features.live_email
              }
              onChange={(event) =>
                setReviewed(event.target.checked ? reviewScope : "")
              }
            />
            <span>
              I approve this exact recipient, message and report link for
              processing by {value.provider}.
            </span>
          </label>
          <div className="heading-actions">
            <button
              className="button"
              type="button"
              disabled={
                busy ||
                !canSend ||
                !capabilities.features.live_email ||
                !deliveryCanApprove(value) ||
                reviewed !== reviewScope
              }
              onClick={() => command.mutate("approve")}
            >
              {busy && command.variables === "approve"
                ? "Approving…"
                : "Approve and queue notice"}
            </button>
            <button
              className="button button-secondary"
              type="button"
              disabled={busy || !canSend}
              onClick={() => command.mutate("deny")}
            >
              Deny this delivery
            </button>
          </div>
          {!deliveryCanApprove(value) && (
            <p className="field-help">
              This approval or report has expired. It cannot authorize a send.
            </p>
          )}
        </section>
      )}
      {canSend &&
        (deliveryCanCancel(value) ||
          value.state === "INDETERMINATE" ||
          deliveryCanRetry(value)) && (
          <section className="panel">
            <h2>Delivery controls</h2>
            {deliveryCanCancel(value) && (
              <button
                className="button button-secondary"
                type="button"
                disabled={busy}
                onClick={() => command.mutate("cancel")}
              >
                Cancel this delivery request
              </button>
            )}
            {value.state === "INDETERMINATE" && (
              <>
                <p>
                  Reconciliation checks for provider evidence and never resends.
                  This connector has no verified lookup yet; inspect the
                  provider dashboard or contact the operator. Creating a second
                  request could duplicate the message.
                </p>
                <button
                  className="button button-secondary"
                  type="button"
                  disabled={busy || !deliveryCanReconcile(value)}
                  onClick={() => command.mutate("reconcile")}
                >
                  {busy || value.reconcile_requested
                    ? "Evidence check pending…"
                    : "Record reconciliation check"}
                </button>
                <p className="field-help">
                  {value.reconciliation_attempts} of 10 reconciliation checks
                  used.
                  {value.reconciliation_attempts >= 10
                    ? " The check limit has been reached; consult provider records."
                    : ""}
                </p>
              </>
            )}
            {deliveryCanRetry(value) && (
              <>
                <p>
                  The previous attempt was definitively not accepted. Retrying
                  submits this same approved payload again, within the remaining
                  attempt and authorization limits.
                </p>
                <button
                  className="button button-secondary"
                  type="button"
                  disabled={busy || !capabilities.features.live_email}
                  onClick={() => command.mutate("retry")}
                >
                  {busy ? "Queuing retry…" : "Retry this unaccepted submission"}
                </button>
              </>
            )}
          </section>
        )}
      <section className="panel">
        <h2>Delivery history and evidence</h2>
        <ErrorNotice
          error={events.error || attempts.error}
          onRetry={() => {
            void events.refetch();
            void attempts.refetch();
          }}
        />
        <ol className="step-list">
          {events.data?.map((event) => (
            <li className="step-item" key={event.sequence}>
              <span className="step-number">{event.sequence}</span>
              <div>
                <strong>
                  {event.event_type.replaceAll(".", " ").replaceAll("_", " ")}
                </strong>
                <p>
                  {shortDate(event.created_at)} ·{" "}
                  {event.state.toLowerCase().replaceAll("_", " ")}
                </p>
                {event.error_code && (
                  <span className="error-code">{event.error_code}</span>
                )}
              </div>
            </li>
          ))}
        </ol>
        <details>
          <summary>
            Inspect {attempts.data?.length ?? 0} provider attempts
          </summary>
          {attempts.data?.map((attempt) => (
            <div key={attempt.id}>
              <h3>
                Attempt {attempt.number} · {attempt.kind.toLowerCase()}
              </h3>
              <p>
                {attempt.state.toLowerCase().replaceAll("_", " ")} ·{" "}
                {shortDate(attempt.started_at)}
              </p>
              {reconciliationEvidence(attempt) && (
                <p className="field-help">{reconciliationEvidence(attempt)}</p>
              )}
              {attempt.provider_message_id && (
                <p className="field-help delivery-break">
                  Provider message reference: {attempt.provider_message_id}
                </p>
              )}
              {attempt.provider_request_id && (
                <p className="field-help delivery-break">
                  Provider request reference: {attempt.provider_request_id}
                </p>
              )}
            </div>
          ))}
        </details>
      </section>
      <section className="panel">
        <h2>Immutable delivery scope</h2>
        <dl className="detail-list">
          <div>
            <dt>Provider</dt>
            <dd>{value.provider}</dd>
          </div>
          <div>
            <dt>Template</dt>
            <dd>{value.template_version}</dd>
          </div>
          <div>
            <dt>Submission attempts</dt>
            <dd>
              {value.attempts} of {value.max_attempts}
            </dd>
          </div>
          <div>
            <dt>Delivery expires</dt>
            <dd>{shortDate(value.expires_at)}</dd>
          </div>
          <div>
            <dt>Report retained until</dt>
            <dd>{shortDate(value.artifact_expires_at)}</dd>
          </div>
        </dl>
        <details>
          <summary>Inspect integrity references</summary>
          <dl className="detail-list">
            <div>
              <dt>Payload hash</dt>
              <dd className="delivery-break">{value.payload_hash}</dd>
            </div>
            <div>
              <dt>Execution hash</dt>
              <dd className="delivery-break">{value.execution_hash}</dd>
            </div>
            <div>
              <dt>Report digest</dt>
              <dd className="delivery-break">{value.artifact_sha256}</dd>
            </div>
            <div>
              <dt>Message ID</dt>
              <dd className="delivery-break">{value.payload.message_id}</dd>
            </div>
          </dl>
        </details>
        <Link
          className="text-link"
          to={`/app/workflows/${value.workflow_id}/delivery`}
        >
          Manage standing delivery authorizations
        </Link>
      </section>
    </>
  );
}
