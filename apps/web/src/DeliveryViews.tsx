import { Link } from "react-router-dom";
import { failureMessage } from "./api";
import type {
  Delivery,
  DeliveryPayload,
  DeliveryProvider,
  DeliverySetup,
  StandingAuthorization,
} from "./delivery";
import { deliveryStateMessage, standingState } from "./delivery";
import { shortDate, Status } from "./ui";

export function DeliverySetupNotice({ setup }: { setup: DeliverySetup }) {
  if (setup.enabled)
    return (
      <p className="field-help">
        Delivery is restricted to your verified address:{" "}
        <strong>{setup.verified_recipient}</strong>. The provider receives a
        report notice and an authenticated application link.
      </p>
    );
  return (
    <div className="notice notice-warning" role="status">
      <div>
        <strong>Report email needs setup</strong>
        <p>{failureMessage(setup.reason_code ?? "DELIVERY_NOT_CONFIGURED")}</p>
        <p>Your successful run and private download remain available.</p>
      </div>
    </div>
  );
}
export function DeliveryProviderSelect({
  providers,
  selected,
  disabled,
  onChange,
}: {
  providers: DeliveryProvider[];
  selected: string;
  disabled: boolean;
  onChange: (id: string) => void;
}) {
  return (
    <div>
      <label htmlFor="delivery-provider">
        Delivery provider and verified sender
      </label>
      <select
        id="delivery-provider"
        value={selected}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">Choose a sender</option>
        {providers.map((provider) => (
          <option
            key={provider.id}
            value={provider.id}
            disabled={!provider.available}
          >
            {provider.label} · {provider.sender}
            {!provider.available ? " · unavailable" : ""}
          </option>
        ))}
      </select>
    </div>
  );
}
export function DeliveryPayloadPreview({
  payload,
  runId,
}: {
  payload: DeliveryPayload;
  runId: string;
}) {
  return (
    <section className="panel" aria-labelledby="delivery-payload-heading">
      <p className="eyebrow">EXACT MESSAGE PREVIEW</p>
      <h2 id="delivery-payload-heading">
        Review what the provider will process
      </h2>
      <dl className="detail-list">
        <div>
          <dt>From</dt>
          <dd>{payload.sender}</dd>
        </div>
        <div>
          <dt>To</dt>
          <dd>{payload.recipient}</dd>
        </div>
        <div>
          <dt>Subject</dt>
          <dd>{payload.subject}</dd>
        </div>
        <div>
          <dt>Attachments</dt>
          <dd>None</dd>
        </div>
      </dl>
      <h3>Plain text message</h3>
      <pre className="delivery-body">{payload.text_body}</pre>
      <p className="field-help">
        Authenticated report link:{" "}
        <span className="delivery-break">{payload.app_link}</span>
      </p>
      <Link className="text-link" to={`/app/runs/${runId}`}>
        Open the private report in this workspace
      </Link>
      <p className="field-help">
        The link grants no access by itself. The recipient must sign in with the
        account that created the report.
      </p>
    </section>
  );
}
export function DeliveryTemplatePreview({
  template,
}: {
  template: DeliverySetup["template"];
}) {
  return (
    <details open>
      <summary>Review the fixed notice template</summary>
      <dl className="detail-list">
        <div>
          <dt>Subject</dt>
          <dd>{template.subject}</dd>
        </div>
        <div>
          <dt>Template version</dt>
          <dd>{template.version}</dd>
        </div>
      </dl>
      <pre className="delivery-body">{template.text_body}</pre>
      <p className="field-help delivery-break">
        Application link pattern: {template.app_link_pattern}
      </p>
      <p className="field-help">
        The {"{run_id}"} placeholder is replaced with the successful report
        run's ID. It is not a public download link. No attachments are sent.
      </p>
    </details>
  );
}
export function DeliveryHistory({ deliveries }: { deliveries: Delivery[] }) {
  return (
    <section className="panel recent-runs">
      <div className="section-heading">
        <div>
          <p className="eyebrow">DELIVERY HISTORY</p>
          <h2>Report notices</h2>
        </div>
      </div>
      {deliveries.length ? (
        <>
          {deliveries.map((delivery) => (
            <Link to={`/app/deliveries/${delivery.id}`} key={delivery.id}>
              <Status state={delivery.state} />
              <span>{delivery.payload.subject}</span>
              <span>
                {delivery.payload.recipient} · {shortDate(delivery.created_at)}
              </span>
              <span className="text-link">Review delivery</span>
            </Link>
          ))}
        </>
      ) : (
        <p className="muted">
          No delivery requests have been prepared for this run.
        </p>
      )}
    </section>
  );
}
export function DeliveryOutcome({ delivery }: { delivery: Delivery }) {
  return (
    <section className="panel" aria-live="polite">
      <div className="section-heading">
        <h2>Delivery status</h2>
        <Status state={delivery.state} />
      </div>
      <p>{deliveryStateMessage(delivery.state)}</p>
      {delivery.error_code && (
        <p className="field-help">
          {failureMessage(delivery.error_code)}{" "}
          <span className="error-code">{delivery.error_code}</span>
        </p>
      )}
      {delivery.cancel_requested && (
        <p className="field-help">
          Cancellation was requested. It cannot recall a provider submission
          that already happened.
        </p>
      )}
      {delivery.standing_authorization_id && (
        <p className="field-help">
          This request uses a previously granted standing authorization.{" "}
          <Link
            className="text-link"
            to={`/app/workflows/${delivery.workflow_id}/delivery`}
          >
            Review its scope
          </Link>
          .
        </p>
      )}
    </section>
  );
}
export function StandingScope({
  authorization,
}: {
  authorization: StandingAuthorization;
}) {
  return (
    <>
      <div className="section-heading">
        <h3>Published version {authorization.revision}</h3>
        <Status state={standingState(authorization)} />
      </div>
      <dl className="detail-list">
        <div>
          <dt>Sender</dt>
          <dd>{authorization.sender}</dd>
        </div>
        <div>
          <dt>Verified recipient</dt>
          <dd>{authorization.recipient}</dd>
        </div>
        <div>
          <dt>Provider</dt>
          <dd>{authorization.provider}</dd>
        </div>
        <div>
          <dt>Template</dt>
          <dd>{authorization.template_version}</dd>
        </div>
        <div>
          <dt>Usage</dt>
          <dd>
            {authorization.used_count} of {authorization.max_uses} notices · at
            most {authorization.daily_limit} per day
          </dd>
        </div>
        <div>
          <dt>Expires</dt>
          <dd>{shortDate(authorization.expires_at)}</dd>
        </div>
      </dl>
      <details>
        <summary>Inspect pinned authorization scope</summary>
        <dl className="detail-list">
          <div>
            <dt>Execution hash</dt>
            <dd className="delivery-break">{authorization.execution_hash}</dd>
          </div>
          <div>
            <dt>Sender identity hash</dt>
            <dd className="delivery-break">
              {authorization.sender_identity_hash}
            </dd>
          </div>
          <div>
            <dt>Scope hash</dt>
            <dd className="delivery-break">{authorization.scope_hash}</dd>
          </div>
        </dl>
      </details>
    </>
  );
}
