import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { ReactNode } from "react";
import { failureMessage, type Run } from "./api";
import {
  deliveryActive,
  deliveryPolling,
  deliveryCanReconcile,
  reconciliationEvidence,
  deliveryCanApprove,
  deliveryCanCancel,
  deliveryCanRetry,
  deliveryRetained,
  deliveryStateMessage,
  standingActive,
  standingBoundsValid,
  standingMatches,
  standingState,
  type Delivery,
  type DeliveryProvider,
  type DeliverySetup,
  type StandingAuthorization,
} from "./delivery";
import {
  DeliveryHistory,
  DeliveryOutcome,
  DeliveryPayloadPreview,
  DeliveryProviderSelect,
  DeliverySetupNotice,
  DeliveryTemplatePreview,
  StandingScope,
} from "./DeliveryViews";

const now = Date.parse("2026-11-19T12:00:00Z");
const provider: DeliveryProvider = {
  id: "transactional",
  label: "Approved email",
  profile: "resend",
  sender: "reports@example.invalid",
  sender_identity_hash: "c".repeat(64),
  policy_version: "v1",
  template_version: "private-report-link-v1",
  available: true,
  reason_code: null,
};
const run: Run = {
  id: "run",
  workspace_id: "workspace",
  workflow_id: "workflow",
  revision: 3,
  state: "SUCCEEDED",
  state_version: 4,
  execution_hash: "e".repeat(64),
  inputs: { sales_file: "input" },
  presentation: {},
  outputs: { report: "artifact" },
  error_code: null,
  expires_at: "2026-12-19T12:00:00Z",
  created_at: "2026-11-19T11:00:00Z",
  started_at: null,
  finished_at: "2026-11-19T11:01:00Z",
};
function effect(changes: Partial<Delivery> = {}): Delivery {
  return {
    id: "delivery",
    workspace_id: "workspace",
    run_id: "run",
    workflow_id: "workflow",
    revision: 3,
    execution_hash: run.execution_hash,
    artifact_id: "artifact",
    artifact_sha256: "a".repeat(64),
    artifact_expires_at: "2026-11-22T12:00:00Z",
    recipient_binding_id: "binding",
    provider: provider.id,
    sender_identity_hash: provider.sender_identity_hash,
    template_version: provider.template_version,
    standing_authorization_id: null,
    payload_hash: "b".repeat(64),
    payload: {
      template_version: provider.template_version,
      sender: provider.sender,
      recipient: "owner@example.invalid",
      subject: "Private report ready",
      text_body: "Your report is ready.\nSign in to view it.",
      app_link: "https://app.example.invalid/app/runs/run",
      message_id: "message@example.invalid",
      created_at: "2026-11-19T11:02:00Z",
      html_body: null,
      attachments: [],
    },
    state: "AWAITING_APPROVAL",
    state_version: 1,
    attempts: 0,
    reconcile_requested: false,
    reconciliation_attempts: 0,
    max_attempts: 3,
    cancel_requested: false,
    error_code: null,
    approval_expires_at: "2026-11-20T12:00:00Z",
    created_at: "2026-11-19T11:02:00Z",
    expires_at: "2026-11-21T12:00:00Z",
    finished_at: null,
    ...changes,
  };
}
function authorization(
  changes: Partial<StandingAuthorization> = {},
): StandingAuthorization {
  return {
    id: "authorization",
    workspace_id: "workspace",
    workflow_id: "workflow",
    revision: 3,
    execution_hash: run.execution_hash,
    recipient_binding_id: "binding",
    recipient: "owner@example.invalid",
    sender: provider.sender,
    provider: provider.id,
    sender_identity_hash: provider.sender_identity_hash,
    template_version: provider.template_version,
    scope_hash: "s".repeat(64),
    daily_limit: 3,
    max_uses: 5,
    used_count: 0,
    created_at: "2026-11-19T11:00:00Z",
    expires_at: "2026-11-26T12:00:00Z",
    revoked_at: null,
    state_version: 1,
    ...changes,
  };
}
const setup: DeliverySetup = {
  enabled: true,
  reason_code: null,
  verified_recipient: "owner@example.invalid",
  providers: [provider],
  template: {
    version: provider.template_version,
    subject: "Your workflow · report ready",
    text_body:
      "Open your private report:\nhttps://app.example.invalid/app/runs/{run_id}",
    app_link_pattern: "https://app.example.invalid/app/runs/{run_id}",
  },
};
function render(node: ReactNode) {
  return renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
}

describe("delivery state and expiry safeguards", () => {
  it("polls an uncertain outcome only while an evidence check is pending", () => {
    expect(deliveryPolling(effect({ state: "INDETERMINATE" }))).toBe(false);
    expect(
      deliveryPolling(
        effect({ state: "INDETERMINATE", reconcile_requested: true }),
      ),
    ).toBe(true);
    expect(deliveryPolling(effect({ state: "READY" }))).toBe(true);
    expect(deliveryPolling(effect({ state: "DISPATCHING" }))).toBe(true);
    expect(deliveryPolling(effect({ state: "ACCEPTED" }))).toBe(false);
    expect(deliveryPolling(effect())).toBe(false);
  });
  it("blocks duplicate reconciliation requests and enforces the evidence-check limit", () => {
    expect(
      deliveryCanReconcile(
        effect({ state: "INDETERMINATE", reconciliation_attempts: 9 }),
      ),
    ).toBe(true);
    expect(
      deliveryCanReconcile(
        effect({ state: "INDETERMINATE", reconciliation_attempts: 10 }),
      ),
    ).toBe(false);
    expect(
      deliveryCanReconcile(
        effect({ state: "INDETERMINATE", reconcile_requested: true }),
      ),
    ).toBe(false);
    for (const state of [
      "AWAITING_APPROVAL",
      "READY",
      "DISPATCHING",
      "ACCEPTED",
      "NOT_ACCEPTED",
      "CANCELLED",
    ])
      expect(deliveryCanReconcile(effect({ state }))).toBe(false);
  });
  it("shows unavailable evidence separately without overwriting the primary uncertain outcome or rendering provider bodies", () => {
    const attempt = {
      kind: "RECONCILE",
      finished_at: "2026-11-19T12:00:00Z",
      receipt: {
        code: "RECONCILIATION_UNAVAILABLE",
        message: "PRIVATE_PROVIDER_BODY",
      },
    };
    expect(reconciliationEvidence(attempt)).toContain(
      "outcome remains uncertain",
    );
    expect(reconciliationEvidence(attempt)).toContain("did not resend");
    expect(reconciliationEvidence(attempt)).not.toContain(
      "PRIVATE_PROVIDER_BODY",
    );
    expect(
      reconciliationEvidence({ ...attempt, finished_at: null }),
    ).toBeNull();
    expect(reconciliationEvidence({ ...attempt, kind: "SEND" })).toBeNull();
    expect(
      reconciliationEvidence({
        ...attempt,
        receipt: { code: "PRIVATE_PROVIDER_BODY" },
      }),
    ).not.toContain("PRIVATE_PROVIDER_BODY");
  });
  it("polls worker-owned states without treating approval waits as active execution", () => {
    expect(deliveryActive("READY")).toBe(true);
    expect(deliveryActive("DISPATCHING")).toBe(true);
    for (const state of [
      "AWAITING_APPROVAL",
      "ACCEPTED",
      "NOT_ACCEPTED",
      "INDETERMINATE",
      "CANCELLED",
    ])
      expect(deliveryActive(state)).toBe(false);
  });
  it("requires current approval, live artifact and effect retention before approval", () => {
    expect(deliveryCanApprove(effect(), now)).toBe(true);
    for (const state of [
      "READY",
      "DISPATCHING",
      "ACCEPTED",
      "NOT_ACCEPTED",
      "INDETERMINATE",
      "CANCELLED",
    ])
      expect(deliveryCanApprove(effect({ state }), now)).toBe(false);
    for (const field of [
      "approval_expires_at",
      "artifact_expires_at",
      "expires_at",
    ] as const)
      expect(
        deliveryCanApprove(
          effect({ [field]: new Date(now).toISOString() }),
          now,
        ),
      ).toBe(false);
    expect(deliveryCanApprove(effect({ cancel_requested: true }), now)).toBe(
      false,
    );
    expect(deliveryRetained(effect({ expires_at: "invalid" }), now)).toBe(
      false,
    );
  });
  it("allows cancellation before dispatch without promising recall after provider submission", () => {
    expect(deliveryCanCancel(effect())).toBe(true);
    expect(deliveryCanCancel(effect({ state: "READY" }))).toBe(true);
    for (const state of [
      "DISPATCHING",
      "ACCEPTED",
      "NOT_ACCEPTED",
      "INDETERMINATE",
      "CANCELLED",
    ])
      expect(deliveryCanCancel(effect({ state }))).toBe(false);
    expect(deliveryCanCancel(effect({ cancel_requested: true }))).toBe(false);
  });
  it("permits explicit retry only for definitive nonacceptance within original authorization bounds", () => {
    expect(
      deliveryCanRetry(effect({ state: "NOT_ACCEPTED", attempts: 1 }), now),
    ).toBe(true);
    for (const state of [
      "AWAITING_APPROVAL",
      "READY",
      "DISPATCHING",
      "ACCEPTED",
      "INDETERMINATE",
      "CANCELLED",
    ])
      expect(deliveryCanRetry(effect({ state }), now)).toBe(false);
    expect(
      deliveryCanRetry(effect({ state: "NOT_ACCEPTED", attempts: 3 }), now),
    ).toBe(false);
    expect(
      deliveryCanRetry(
        effect({ state: "NOT_ACCEPTED", cancel_requested: true }),
        now,
      ),
    ).toBe(false);
    for (const field of [
      "approval_expires_at",
      "artifact_expires_at",
      "expires_at",
    ] as const)
      expect(
        deliveryCanRetry(
          effect({
            state: "NOT_ACCEPTED",
            [field]: new Date(now).toISOString(),
          }),
          now,
        ),
      ).toBe(false);
  });
  it("never describes provider acceptance as inbox delivery and never suggests blind retries for unknown outcomes", () => {
    expect(deliveryStateMessage("ACCEPTED")).toContain(
      "does not confirm inbox delivery",
    );
    expect(deliveryStateMessage("INDETERMINATE")).toContain(
      "will not blindly resend",
    );
    expect(deliveryStateMessage("DISPATCHING")).toContain(
      "may already have been accepted",
    );
    for (const key of ["unknown", "constructor", "toString", "__proto__"])
      expect(deliveryStateMessage(key)).toContain("Refresh this delivery");
  });
});

describe("standing authorization scope and bounds", () => {
  it("requires every immutable version, recipient, provider and sender scope field to match", () => {
    expect(
      standingMatches(
        authorization(),
        run,
        provider,
        setup.verified_recipient,
        now,
      ),
    ).toBe(true);
    for (const changes of [
      { workspace_id: "other" },
      { workflow_id: "other" },
      { revision: 4 },
      { execution_hash: "f".repeat(64) },
      { provider: "other" },
      { sender: "changed@example.invalid" },
      { sender_identity_hash: "d".repeat(64) },
      { template_version: "v2" },
      { recipient: "changed@example.invalid" },
      { expires_at: new Date(now).toISOString() },
      { revoked_at: new Date(now).toISOString() },
      { used_count: 5 },
    ])
      expect(
        standingMatches(
          authorization(changes),
          run,
          provider,
          setup.verified_recipient,
          now,
        ),
      ).toBe(false);
    expect(
      standingMatches(
        authorization(),
        { ...run, state: "RUNNING" },
        provider,
        setup.verified_recipient,
        now,
      ),
    ).toBe(false);
    expect(
      standingMatches(
        authorization(),
        run,
        { ...provider, available: false },
        setup.verified_recipient,
        now,
      ),
    ).toBe(false);
    expect(standingMatches(authorization(), run, provider, null, now)).toBe(
      false,
    );
    expect(
      standingMatches(
        authorization(),
        run,
        provider,
        "changed@example.invalid",
        now,
      ),
    ).toBe(false);
  });
  it("keeps revocation, expiry and exhausted limits distinct", () => {
    expect(standingState(authorization(), now)).toBe("ACTIVE");
    expect(
      standingState(
        authorization({ revoked_at: new Date(now).toISOString() }),
        now,
      ),
    ).toBe("REVOKED");
    expect(
      standingState(
        authorization({ expires_at: new Date(now).toISOString() }),
        now,
      ),
    ).toBe("EXPIRED");
    expect(standingState(authorization({ used_count: 5 }), now)).toBe(
      "EXHAUSTED",
    );
    expect(standingActive(authorization({ used_count: 5 }), now)).toBe(false);
  });
  it("validates bounded integer expiry, total-use and daily-use limits", () => {
    expect(standingBoundsValid(7, 5, 3)).toBe(true);
    expect(standingBoundsValid(1, 1, 1)).toBe(true);
    expect(standingBoundsValid(30, 100, 20)).toBe(true);
    for (const values of [
      [0, 5, 3],
      [31, 5, 3],
      [7, 0, 3],
      [7, 101, 3],
      [7, 5, 0],
      [7, 5, 21],
      [1.5, 5, 3],
      [7, 2.5, 3],
      [7, 5, 1.2],
      [Number.NaN, 5, 3],
      [7, Number.POSITIVE_INFINITY, 3],
    ])
      expect(standingBoundsValid(...(values as [number, number, number]))).toBe(
        false,
      );
  });
});

describe("delivery review and setup rendering", () => {
  it("renders exact escaped payload fields and a local authenticated report route without arbitrary external hyperlinks", () => {
    const payload = {
      ...effect().payload,
      sender: "<sender>",
      subject: "<script>stolen</script>",
      text_body: "<img onerror=steal()>\nExact body",
      app_link: "javascript:steal()",
    };
    const html = render(
      <DeliveryPayloadPreview payload={payload} runId="run" />,
    );
    expect(html).toContain("&lt;script&gt;stolen&lt;/script&gt;");
    expect(html).toContain("&lt;img onerror=steal()&gt;");
    expect(html).not.toContain("<script>");
    expect(html).not.toContain('href="javascript:');
    expect(html).toContain("/app/runs/run");
    expect(html).toContain("None");
    expect(html).toContain("link grants no access by itself");
  });
  it("uses server template text and leaves the run placeholder as a pattern", () => {
    const html = render(<DeliveryTemplatePreview template={setup.template} />);
    expect(html).toContain(setup.template.subject);
    expect(html).toContain("{run_id}");
    expect(html).toContain("No attachments are sent");
    expect(html).not.toContain('href="https://');
  });
  it("explains missing provider, sender or owner verification without an enabled send action", () => {
    for (const reason_code of [
      "DELIVERY_DISABLED",
      "DELIVERY_NOT_CONFIGURED",
      "DELIVERY_SENDER_UNVERIFIED",
      "DELIVERY_RECIPIENT_UNVERIFIED",
    ]) {
      const html = render(
        <DeliverySetupNotice
          setup={{ ...setup, enabled: false, reason_code }}
        />,
      );
      expect(html).toContain("Report email needs setup");
      expect(html).toContain("private download remain available");
      expect(html).not.toContain("<button");
    }
    const ready = render(<DeliverySetupNotice setup={setup} />);
    expect(ready).toContain("owner@example.invalid");
    expect(ready).toContain("authenticated application link");
  });
  it("does not preselect a sender or present an unavailable provider as selectable", () => {
    const html = render(
      <DeliveryProviderSelect
        providers={[
          provider,
          { ...provider, id: "unverified", available: false },
        ]}
        selected=""
        disabled={false}
        onChange={() => {}}
      />,
    );
    expect(html).toContain(
      '<option value="" selected="">Choose a sender</option>',
    );
    expect(html).toContain('<option value="unverified" disabled="">');
    expect(html).not.toContain('type="email"');
  });
  it("keeps unknown state guidance and accepted status separate from the successful run", () => {
    const unknown = render(
      <DeliveryOutcome delivery={effect({ state: "INDETERMINATE" })} />,
    );
    expect(unknown).toContain("may have been accepted");
    expect(unknown).not.toContain("Retry this");
    const accepted = render(
      <DeliveryOutcome delivery={effect({ state: "ACCEPTED" })} />,
    );
    expect(accepted).toContain("does not confirm inbox delivery");
    const cancelled = render(
      <DeliveryOutcome
        delivery={effect({ state: "CANCELLED", cancel_requested: true })}
      />,
    );
    expect(cancelled).toContain("cannot recall");
    expect(cancelled).toContain("private PDF remain independent");
  });
  it("retains direct delivery history links and all pinned standing scope fields", () => {
    const history = render(<DeliveryHistory deliveries={[effect()]} />);
    expect(history).toContain("/app/deliveries/delivery");
    expect(history).toContain("owner@example.invalid");
    expect(render(<DeliveryHistory deliveries={[]} />)).toContain(
      "No delivery requests",
    );
    const scope = render(<StandingScope authorization={authorization()} />);
    expect(scope).toContain("Published version 3");
    expect(scope).toContain(run.execution_hash);
    expect(scope).toContain(provider.sender_identity_hash);
    expect(scope).toContain("at most 3 per day");
    expect(scope).toContain("0 of 5 notices");
  });
  it("maps setup errors safely without accepting inherited property names as messages", () => {
    expect(failureMessage("DELIVERY_STATE_CONFLICT")).toContain(
      "Refresh and review",
    );
    for (const code of ["constructor", "__proto__", "toString"])
      expect(failureMessage(code)).toContain("request could not be completed");
  });
});
