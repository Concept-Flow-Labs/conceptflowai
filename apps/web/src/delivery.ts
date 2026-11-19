import type { components } from "./generated/api";
import type { Run } from "./api";

export type DeliverySetup = components["schemas"]["DeliverySetupView"];
export type DeliveryProvider = components["schemas"]["DeliveryProviderView"];
export type Delivery = components["schemas"]["DeliveryEffectView"];
export type DeliveryPayload = components["schemas"]["DeliveryPayloadView"];
export type DeliveryEvent = components["schemas"]["DeliveryEventView"];
export type DeliveryAttempt = components["schemas"]["DeliveryAttemptView"];
export type StandingAuthorization =
  components["schemas"]["StandingAuthorizationView"];

export function deliveryActive(state: string): boolean {
  return ["READY", "DISPATCHING"].includes(state);
}
export function deliveryPolling(
  delivery: Pick<Delivery, "state" | "reconcile_requested">,
): boolean {
  return (
    deliveryActive(delivery.state) ||
    (delivery.state === "INDETERMINATE" && delivery.reconcile_requested)
  );
}
export function deliveryCanReconcile(
  delivery: Pick<
    Delivery,
    "state" | "reconcile_requested" | "reconciliation_attempts"
  >,
): boolean {
  return (
    delivery.state === "INDETERMINATE" &&
    !delivery.reconcile_requested &&
    delivery.reconciliation_attempts < 10
  );
}
export function reconciliationEvidence(
  attempt: Pick<DeliveryAttempt, "kind" | "receipt" | "finished_at">,
): string | null {
  if (attempt.kind !== "RECONCILE" || !attempt.finished_at) return null;
  return attempt.receipt &&
    Object.hasOwn(attempt.receipt, "code") &&
    attempt.receipt.code === "RECONCILIATION_UNAVAILABLE"
    ? "No verified provider lookup is available. Check the provider dashboard. This evidence check did not resend the message; its outcome remains uncertain."
    : "An evidence check was recorded. Review the current delivery outcome; this check did not resend the message.";
}
export function deliveryRetained(
  delivery: Delivery,
  now = Date.now(),
): boolean {
  return (
    Date.parse(delivery.expires_at) > now &&
    Date.parse(delivery.artifact_expires_at) > now
  );
}
export function deliveryCanApprove(
  delivery: Delivery,
  now = Date.now(),
): boolean {
  return (
    delivery.state === "AWAITING_APPROVAL" &&
    !delivery.cancel_requested &&
    deliveryRetained(delivery, now) &&
    Date.parse(delivery.approval_expires_at) > now
  );
}
export function deliveryCanCancel(delivery: Delivery): boolean {
  return (
    ["AWAITING_APPROVAL", "READY"].includes(delivery.state) &&
    !delivery.cancel_requested
  );
}
export function deliveryCanRetry(
  delivery: Delivery,
  now = Date.now(),
): boolean {
  return (
    delivery.state === "NOT_ACCEPTED" &&
    !delivery.cancel_requested &&
    delivery.attempts < delivery.max_attempts &&
    deliveryRetained(delivery, now) &&
    Date.parse(delivery.approval_expires_at) > now
  );
}
export function standingActive(
  authorization: StandingAuthorization,
  now = Date.now(),
): boolean {
  return (
    !authorization.revoked_at &&
    Date.parse(authorization.expires_at) > now &&
    authorization.used_count < authorization.max_uses
  );
}
export function standingMatches(
  authorization: StandingAuthorization,
  run: Run,
  provider: DeliveryProvider,
  recipient: string | null,
  now = Date.now(),
): boolean {
  return (
    run.state === "SUCCEEDED" &&
    provider.available &&
    standingActive(authorization, now) &&
    authorization.workspace_id === run.workspace_id &&
    authorization.workflow_id === run.workflow_id &&
    authorization.revision === run.revision &&
    authorization.execution_hash === run.execution_hash &&
    authorization.provider === provider.id &&
    authorization.sender === provider.sender &&
    authorization.sender_identity_hash === provider.sender_identity_hash &&
    authorization.template_version === provider.template_version &&
    authorization.recipient === recipient
  );
}
export function standingBoundsValid(
  days: number,
  uses: number,
  daily: number,
): boolean {
  return (
    Number.isInteger(days) &&
    days >= 1 &&
    days <= 30 &&
    Number.isInteger(uses) &&
    uses >= 1 &&
    uses <= 100 &&
    Number.isInteger(daily) &&
    daily >= 1 &&
    daily <= 20
  );
}
export function standingState(
  authorization: StandingAuthorization,
  now = Date.now(),
): string {
  return authorization.revoked_at
    ? "REVOKED"
    : Date.parse(authorization.expires_at) <= now
      ? "EXPIRED"
      : authorization.used_count >= authorization.max_uses
        ? "EXHAUSTED"
        : "ACTIVE";
}
export function deliveryStateMessage(state: string): string {
  const messages: Record<string, string> = {
    AWAITING_APPROVAL:
      "Review the exact message below. Nothing has been submitted to the email provider.",
    READY: "This message is authorized and waiting for the delivery worker.",
    DISPATCHING:
      "A provider submission is in progress. It may already have been accepted; stopping this page does not cancel it.",
    ACCEPTED:
      "The email provider accepted the submission. This does not confirm inbox delivery or that the message was read.",
    NOT_ACCEPTED:
      "The provider definitively did not accept this submission. A separate, explicit retry may be available within its limits.",
    INDETERMINATE:
      "The provider outcome is uncertain. The message may have been accepted. Check provider records before taking further action; this application will not blindly resend it.",
    CANCELLED:
      "This delivery request is closed. The report run and its private PDF remain independent.",
  };
  return Object.hasOwn(messages, state)
    ? messages[state]
    : "Refresh this delivery to inspect its current state.";
}
