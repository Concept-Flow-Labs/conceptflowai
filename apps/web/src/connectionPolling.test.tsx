import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import {
  cadencePayload,
  connectionCanActivate,
  connectionPollingInterval,
  connectionReviewKey,
  historicalReadKey,
  pollBudget,
  pollIntervalValid,
  type Connection,
  type ConnectionProvider,
  type ConnectionPoll,
} from "./connections";
import {
  PollHistory,
  PollingEditor,
  PollingScope,
} from "./ConnectionPollingViews";
import type { InputCollection } from "./scheduling";

const provider: ConnectionProvider = {
  id: "sales",
  label: "Sales inbox",
  provider: "imap",
  server: "imap.example.test",
  folder: "Reports",
  account_identity: "sales@example.test",
  policy_hash: "p".repeat(64),
  source_identity: "s".repeat(64),
  credential_version: 1,
  daily_request_limit: 5000,
  max_messages_per_import: 5,
  max_import_bytes: 1048576,
  grant_max_days: 30,
  request_allowance: 240,
  minimum_poll_minutes: 72,
  minimum_poll_worst_case_requests_per_day: 4800,
  poll_quota_shared_with_manual: true,
};
const collection: InputCollection = {
  id: "collection",
  workspace_id: "workspace",
  owner_user_id: "owner",
  name: "Fresh sales",
  source_format: "csv",
  required_columns: ["region", "revenue"],
  sheet_name: null,
  header_row: 1,
  max_size_bytes: 1048576,
  policy_version: 1,
  policy_hash: "c".repeat(64),
  state: "ACTIVE",
  state_version: 1,
  created_at: "2026-11-19T11:00:00Z",
  updated_at: "2026-11-19T11:00:00Z",
};
const grant: Connection = {
  id: "grant",
  workspace_id: "workspace",
  owner_user_id: "owner",
  name: "Sales source",
  provider: "imap",
  policy_id: provider.id,
  policy_hash: provider.policy_hash,
  source_identity: provider.source_identity,
  credential_version: 1,
  collection_id: collection.id,
  collection_policy_version: 1,
  collection_policy_hash: collection.policy_hash,
  authorized_role: "owner",
  daily_request_limit: 5000,
  max_messages_per_import: 5,
  max_import_bytes: 1048576,
  requests_per_operation: 40,
  grant_max_days: 30,
  start_mode: "new_only",
  scope_hash: "h".repeat(64),
  state: "DRAFT",
  state_version: 3,
  revocation_generation: 1,
  expires_at: "2026-12-19T12:00:00Z",
  authorized_at: null,
  replaces_connection_id: null,
  error_code: null,
  created_at: "2026-11-19T11:00:00Z",
  updated_at: "2026-11-19T11:00:00Z",
  poll_every_minutes: null,
  next_poll_at: null,
};
function render(node: ReactNode) {
  return renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
}

describe("reviewed optional source cadence", () => {
  it("keeps manual payloads and review identity backward compatible by omitting null cadence", () => {
    expect(cadencePayload(null)).toEqual({});
    expect(cadencePayload(120)).toEqual({ poll_every_minutes: 120 });
    const old = historicalReadKey(
      "workspace",
      provider,
      collection,
      7,
      "existing",
      null,
    );
    expect(
      historicalReadKey(
        "workspace",
        provider,
        collection,
        7,
        "existing",
        null,
        null,
      ),
    ).toBe(old);
    expect(
      historicalReadKey(
        "workspace",
        provider,
        collection,
        7,
        "existing",
        null,
        120,
      ),
    ).not.toBe(old);
  });
  it("uses the server minimum affordable cadence and validates the full integer range", () => {
    expect(pollIntervalValid(provider, null)).toBe(true);
    expect(pollIntervalValid(provider, 72)).toBe(true);
    expect(pollIntervalValid(provider, 120)).toBe(true);
    expect(pollIntervalValid(provider, 1440)).toBe(true);
    for (const minutes of [0, 4, 5, 71, 72.5, 1441, Number.NaN, Infinity])
      expect(pollIntervalValid(provider, minutes)).toBe(false);
    expect(pollIntervalValid(undefined, 120)).toBe(false);
    expect(
      pollIntervalValid({ ...provider, minimum_poll_minutes: null }, 120),
    ).toBe(false);
    expect(
      pollIntervalValid({ ...provider, daily_request_limit: 1000 }, 120),
    ).toBe(false);
  });
  it("shows conservative whole UTC-day request budgets without treating manual quota as separate", () => {
    expect(pollBudget(240, 72)).toEqual({
      pollsPerDay: 20,
      requestsPerDay: 4800,
    });
    expect(pollBudget(240, 120)).toEqual({
      pollsPerDay: 12,
      requestsPerDay: 2880,
    });
    expect(pollBudget(240, 100)).toEqual({
      pollsPerDay: 15,
      requestsPerDay: 3600,
    });
    expect(pollBudget(240, 1440)).toEqual({
      pollsPerDay: 1,
      requestsPerDay: 240,
    });
    expect(pollBudget(Number.MAX_SAFE_INTEGER, 5)).toBeNull();
  });
  it("invalidates activation and historical-read review for a changed interval", () => {
    const first = { ...grant, poll_every_minutes: 120 };
    const second = { ...grant, poll_every_minutes: 180 };
    expect(connectionReviewKey(first, '"3"', provider, collection)).not.toBe(
      connectionReviewKey(second, '"3"', provider, collection),
    );
    expect(
      historicalReadKey(
        "workspace",
        provider,
        collection,
        7,
        "existing",
        null,
        120,
      ),
    ).not.toBe(
      historicalReadKey(
        "workspace",
        provider,
        collection,
        7,
        "existing",
        null,
        180,
      ),
    );
    expect(
      connectionCanActivate(
        { ...grant, poll_every_minutes: 5 },
        provider,
        collection,
        "owner",
        true,
        Date.parse("2026-11-19T12:00:00Z"),
      ),
    ).toBe(false);
  });
  it("refreshes only active reviewed polling grants and stops automatic refresh for paused/disabled authority", () => {
    const active = { ...grant, state: "ACTIVE", poll_every_minutes: 120 };
    expect(connectionPollingInterval(active, true)).toBe(30000);
    for (const state of ["DRAFT", "PAUSED", "NEEDS_AUTH", "REVOKED", "UNKNOWN"])
      expect(connectionPollingInterval({ ...active, state }, true)).toBe(false);
    expect(connectionPollingInterval(active, false)).toBe(false);
    expect(
      connectionPollingInterval({ ...active, poll_every_minutes: null }, true),
    ).toBe(false);
  });
});

describe("polling review and occurrence history", () => {
  it("starts with manual mode and exposes the reviewed 120-minute preset only when selected", () => {
    const manual = render(
      <PollingEditor
        provider={provider}
        minutes={null}
        intervalDraft={120}
        disabled={false}
        onModeChange={() => undefined}
        onIntervalChange={() => undefined}
      />,
    );
    expect(manual.match(/<option[^>]+selected[^>]*>/)?.[0]).toContain(
      'value="manual"',
    );
    expect(manual).not.toContain('type="number"');
    const reviewed = render(
      <PollingEditor
        provider={provider}
        minutes={120}
        intervalDraft={120}
        disabled={false}
        onModeChange={() => undefined}
        onIntervalChange={() => undefined}
      />,
    );
    expect(reviewed).toContain('min="72"');
    expect(reviewed).toContain('value="120"');
    expect(reviewed).toContain("2,880 requests/day");
    expect(reviewed).toContain(
      "manual imports share one source-request budget",
    );
    expect(reviewed).toContain("first poll due immediately");
  });
  it("identifies over-budget input and unavailable cadence without enabling a false schedule", () => {
    const overBudget = render(
      <PollingEditor
        provider={provider}
        minutes={5}
        intervalDraft={5}
        disabled={false}
        onModeChange={() => undefined}
        onIntervalChange={() => undefined}
      />,
    );
    expect(overBudget).toContain("exceeding the policy");
    const unavailable = render(
      <PollingEditor
        provider={{
          ...provider,
          minimum_poll_minutes: null,
          minimum_poll_worst_case_requests_per_day: null,
        }}
        minutes={null}
        intervalDraft={120}
        disabled={false}
        onModeChange={() => undefined}
        onIntervalChange={() => undefined}
      />,
    );
    expect(unavailable).toContain("No polling interval fits");
    expect(unavailable.match(/<option value="interval"[^>]*>/)?.[0]).toContain(
      "disabled",
    );
  });
  it("shows the pinned interval and next UTC slot while preserving explicit pause/review semantics", () => {
    const html = render(
      <PollingScope
        connection={{
          ...grant,
          state: "ACTIVE",
          poll_every_minutes: 120,
          next_poll_at: "2026-11-19T12:00:00+02:00",
        }}
      />,
    );
    expect(html).toContain("Every 120 minutes");
    expect(html).toContain("2026-11-19 10:00:00 UTC");
    expect(html).toContain("2,880 / 5,000");
    expect(html).toContain("does not resume itself");
    const paused = render(
      <PollingScope
        connection={{ ...grant, state: "PAUSED", poll_every_minutes: 120 }}
      />,
    );
    expect(paused).toContain("No active polling slot");
  });
  it("keeps accepted slots separate from import success and shows skipped reasons without a fabricated job", () => {
    const occurrence: ConnectionPoll = {
      id: "occurrence",
      connection_id: grant.id,
      connection_version: 3,
      revocation_generation: 1,
      scope_hash: grant.scope_hash,
      due_from: "2026-11-19T10:00:00Z",
      scheduled_for: "2026-11-19T12:00:00Z",
      state: "ACCEPTED",
      skipped_count: 1,
      error_code: null,
      job_id: "import",
      created_at: "2026-11-19T12:00:01Z",
    };
    const accepted = render(<PollHistory occurrences={[occurrence]} />);
    expect(accepted).toContain('href="/app/connection-imports/import"');
    expect(accepted).toContain("1 earlier slots skipped");
    expect(accepted).toContain("only queues an import");
    const skipped = render(
      <PollHistory
        occurrences={[
          {
            ...occurrence,
            state: "SKIPPED",
            error_code: "SOURCE_POLL_OVERLAP",
            job_id: null,
          },
        ]}
      />,
    );
    expect(skipped).toContain("already active");
    expect(skipped).not.toContain("href=");
    expect(render(<PollHistory occurrences={[]} />)).toContain(
      "No polling occurrence",
    );
  });
});
