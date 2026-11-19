import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  canManageConnections,
  cancelConnectionImport,
  changeConnectionState,
  connectionCanActivate,
  connectionCanImport,
  connectionCollectionMatches,
  connectionEtagValid,
  connectionImportActive,
  connectionPolicyMatches,
  connectionRetryEligible,
  connectionReviewKey,
  historicalReadKey,
  startConnectionImport,
  type Connection,
  type ConnectionProvider,
  type ConnectionImport,
  type ConnectionFile,
} from "./connections";
import {
  ConnectionFileList,
  ConnectionImportStatus,
  ConnectionProviderScope,
  ConnectionScope,
  ConnectionsUnavailable,
} from "./ConnectionViews";
import type { InputCollection } from "./scheduling";
import { failureMessage } from "./api";

const now = Date.parse("2026-11-19T12:00:00Z");
const provider: ConnectionProvider = {
  id: "sales",
  label: "Sales inbox",
  provider: "imap",
  account_identity: "sales@example.test",
  server: "imap.example.test",
  folder: "Reports",
  policy_hash: "p".repeat(64),
  source_identity: "s".repeat(64),
  credential_version: 4,
  daily_request_limit: 1000,
  max_messages_per_import: 5,
  max_import_bytes: 1048576,
  grant_max_days: 30,
  request_allowance: 240,
  minimum_poll_minutes: 360,
  minimum_poll_worst_case_requests_per_day: 960,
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
  credential_version: provider.credential_version,
  collection_id: collection.id,
  collection_policy_version: 1,
  collection_policy_hash: collection.policy_hash,
  authorized_role: "owner",
  daily_request_limit: 1000,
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
};
const job: ConnectionImport = {
  id: "job",
  workspace_id: "workspace",
  owner_user_id: "owner",
  connection_id: grant.id,
  connection_version: 3,
  revocation_generation: 1,
  scope_hash: grant.scope_hash,
  state: "RUNNING",
  state_version: 9,
  retry_of_job_id: null,
  attempts: 1,
  request_allowance: 240,
  request_day: "2026-11-19",
  reservation_state: "CHARGED",
  dispatched_at: "2026-11-19T11:01:00Z",
  file_count: 1,
  total_bytes: 100,
  error_code: null,
  expires_at: "2026-11-19T12:15:00Z",
  created_at: "2026-11-19T12:00:00Z",
  updated_at: "2026-11-19T12:00:00Z",
  finished_at: null,
};
const file: ConnectionFile = {
  id: "file",
  collection_id: collection.id,
  artifact_id: "artifact",
  file_name: "sales.csv",
  media_type: "text/csv",
  sha256: "f".repeat(64),
  size_bytes: 100,
  state: "SCAN_PENDING",
  input_item_id: null,
  error_code: null,
  created_at: job.created_at,
};
function render(node: ReactNode): string {
  return renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
}
afterEach(() => vi.unstubAllGlobals());

describe("scoped source grants", () => {
  it("limits management to current owner/admin/builder roles", () => {
    for (const role of ["owner", "admin", "builder"])
      expect(canManageConnections(role)).toBe(true);
    for (const role of ["viewer", "operator", "", "constructor"])
      expect(canManageConnections(role)).toBe(false);
  });
  it("activates only matching reviewed draft or paused grants while enabled", () => {
    for (const state of ["DRAFT", "PAUSED"])
      expect(
        connectionCanActivate(
          { ...grant, state },
          provider,
          collection,
          "owner",
          true,
          now,
        ),
      ).toBe(true);
    for (const state of ["ACTIVE", "REVOKED", "NEEDS_AUTH", "UNKNOWN"])
      expect(
        connectionCanActivate(
          { ...grant, state },
          provider,
          collection,
          "owner",
          true,
          now,
        ),
      ).toBe(false);
    expect(
      connectionCanActivate(grant, provider, collection, "owner", false, now),
    ).toBe(false);
    expect(
      connectionCanActivate(grant, provider, collection, "builder", true, now),
    ).toBe(false);
    expect(
      connectionCanActivate(
        { ...grant, expires_at: new Date(now).toISOString() },
        provider,
        collection,
        "owner",
        true,
        now,
      ),
    ).toBe(false);
  });
  it("rejects policy identity, account, credential or availability changes", () => {
    expect(connectionPolicyMatches(grant, provider)).toBe(true);
    for (const changed of [
      undefined,
      { ...provider, id: "other" },
      { ...provider, policy_hash: "other" },
      { ...provider, source_identity: "other" },
      { ...provider, credential_version: 5 },
    ])
      expect(connectionPolicyMatches(grant, changed)).toBe(false);
  });
  it("pins owned collection identity, workspace, active state, version and hash", () => {
    expect(connectionCollectionMatches(grant, collection)).toBe(true);
    for (const changed of [
      undefined,
      { ...collection, id: "other" },
      { ...collection, owner_user_id: "other" },
      { ...collection, workspace_id: "other" },
      { ...collection, state: "PAUSED" },
      { ...collection, policy_version: 2 },
      { ...collection, policy_hash: "other" },
    ])
      expect(connectionCollectionMatches(grant, changed)).toBe(false);
  });
  it("blocks import overlap including unknown future job states", () => {
    const active = { ...grant, state: "ACTIVE" };
    expect(
      connectionCanImport(active, provider, collection, "owner", true, [], now),
    ).toBe(true);
    for (const state of [
      "QUEUED",
      "RUNNING",
      "WAITING_SCAN",
      "FINALIZING",
      "UNKNOWN",
    ])
      expect(
        connectionCanImport(
          active,
          provider,
          collection,
          "owner",
          true,
          [{ ...job, state }],
          now,
        ),
      ).toBe(false);
    for (const state of ["SUCCEEDED", "FAILED", "CANCELLED", "NEEDS_ATTENTION"])
      expect(
        connectionCanImport(
          active,
          provider,
          collection,
          "owner",
          true,
          [{ ...job, state }],
          now,
        ),
      ).toBe(true);
    expect(
      connectionCanImport(
        active,
        provider,
        collection,
        "owner",
        false,
        [],
        now,
      ),
    ).toBe(false);
    expect(
      connectionCanImport(grant, provider, collection, "owner", true, [], now),
    ).toBe(false);
  });
  it("polls only pending states and retries only eligible same-connection failures", () => {
    for (const state of ["QUEUED", "RUNNING", "WAITING_SCAN", "FINALIZING"])
      expect(connectionImportActive(state)).toBe(true);
    for (const state of [
      "SUCCEEDED",
      "FAILED",
      "CANCELLED",
      "NEEDS_ATTENTION",
      "UNKNOWN",
    ])
      expect(connectionImportActive(state)).toBe(false);
    for (const state of ["FAILED", "CANCELLED", "NEEDS_ATTENTION"])
      expect(connectionRetryEligible({ ...job, state }, grant)).toBe(true);
    expect(connectionRetryEligible(job, grant)).toBe(false);
    expect(
      connectionRetryEligible(
        { ...job, state: "FAILED", connection_id: "other" },
        grant,
      ),
    ).toBe(false);
    expect(
      connectionRetryEligible(
        { ...job, state: "FAILED", workspace_id: "other" },
        grant,
      ),
    ).toBe(false);
  });
  it("invalidates exact activation/revocation review when ETag, scope or policy changes", () => {
    const key = connectionReviewKey(grant, '"3"', provider, collection);
    expect(
      connectionReviewKey(
        { ...grant, state_version: 4 },
        '"4"',
        provider,
        collection,
      ),
    ).not.toBe(key);
    expect(
      connectionReviewKey(
        { ...grant, scope_hash: "other" },
        '"3"',
        provider,
        collection,
      ),
    ).not.toBe(key);
    expect(
      connectionReviewKey(
        grant,
        '"3"',
        { ...provider, credential_version: 5 },
        collection,
      ),
    ).not.toBe(key);
    expect(
      connectionReviewKey(grant, '"3"', provider, {
        ...collection,
        state_version: 2,
      }),
    ).not.toBe(key);
  });
  it("requires renewed historical consent for changed source, destination, lifetime or reconnect", () => {
    const key = historicalReadKey(
      "workspace",
      provider,
      collection,
      7,
      "existing",
      null,
    );
    for (const changed of [
      historicalReadKey("other", provider, collection, 7, "existing", null),
      historicalReadKey(
        "workspace",
        { ...provider, folder: "Other" },
        collection,
        7,
        "existing",
        null,
      ),
      historicalReadKey(
        "workspace",
        provider,
        { ...collection, policy_hash: "other" },
        7,
        "existing",
        null,
      ),
      historicalReadKey("workspace", provider, collection, 8, "existing", null),
      historicalReadKey("workspace", provider, collection, 7, "new_only", null),
      historicalReadKey(
        "workspace",
        provider,
        collection,
        7,
        "existing",
        "old-grant",
      ),
    ])
      expect(changed).not.toBe(key);
  });
});

describe("exact grant and import commands", () => {
  function fetcher() {
    const fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(job), {
        status: 200,
        headers: { "Content-Type": "application/json", ETag: '"9"' },
      }),
    );
    vi.stubGlobal("fetch", fetch);
    return fetch;
  }
  it("requires an exact quoted numeric ETag before issuing a mutation", () => {
    const fetch = fetcher();
    for (const etag of [null, '"2"', "3", 'W/"3"', '"03"']) {
      expect(connectionEtagValid(grant, etag)).toBe(false);
      expect(() =>
        changeConnectionState(grant, etag, "csrf", "activate"),
      ).toThrow("exact source grant");
    }
    expect(connectionEtagValid({ state_version: 0 }, '"0"')).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
  });
  it("activates only the stored scope hash using the grant ETag and CSRF", async () => {
    const fetch = fetcher();
    await changeConnectionState(grant, '"3"', "csrf", "activate");
    const [url, options] = fetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/connections/grant/activate");
    expect(JSON.parse(String(options.body))).toEqual({
      scope_hash: grant.scope_hash,
    });
    expect(new Headers(options.headers).get("If-Match")).toBe('"3"');
    expect(new Headers(options.headers).get("X-CSRF-Token")).toBe("csrf");
  });
  it("queues an explicit linked retry with connection version and stable key", async () => {
    const fetch = fetcher();
    await startConnectionImport(grant, '"3"', "csrf", "stable-key", job.id);
    const [url, options] = fetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/connections/grant/imports");
    expect(JSON.parse(String(options.body))).toEqual({
      retry_of_job_id: job.id,
    });
    expect(new Headers(options.headers).get("If-Match")).toBe('"3"');
    expect(new Headers(options.headers).get("Idempotency-Key")).toBe(
      "stable-key",
    );
  });
  it("cancels with exact job version independently of feature availability", async () => {
    const fetch = fetcher();
    expect(() => cancelConnectionImport(job, '"3"', "csrf")).toThrow(
      "active import",
    );
    await cancelConnectionImport(job, '"9"', "csrf");
    const [url, options] = fetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/connection-imports/job/cancel");
    expect(new Headers(options.headers).get("If-Match")).toBe('"9"');
    expect(options.body).toBeUndefined();
    expect(() =>
      cancelConnectionImport({ ...job, state: "SUCCEEDED" }, '"9"', "csrf"),
    ).toThrow("active import");
  });
});

describe("truthful private source reviews", () => {
  it("shows disabled/setup requirements without a credential form or working connect action", () => {
    for (const enabled of [true, false]) {
      const html = render(<ConnectionsUnavailable enabled={enabled} />);
      expect(html).toContain("operator");
      expect(html).toContain("pause and revoke");
      expect(html).not.toContain("<button");
      expect(html).not.toContain('type="password"');
    }
  });
  it("escapes account/folder metadata and displays no provider secret", () => {
    const html = render(
      <ConnectionProviderScope
        provider={{
          ...provider,
          account_identity: '<img src=x onerror="x">',
          folder: "<script>bad()</script>",
        }}
      />,
    );
    expect(html).toContain("&lt;img");
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).not.toContain("<img src=x");
  });
  it("makes baseline, pinned identity, expiration and collection enrollment explicit", () => {
    const html = render(
      <ConnectionScope
        connection={grant}
        provider={provider}
        collection={collection}
      />,
    );
    expect(html).toContain("first import establishes its baseline");
    expect(html).toContain(grant.source_identity);
    expect(html).toContain(grant.collection_policy_hash);
    expect(html).toContain(
      "Already active schedules may consume newly enrolled files",
    );
    expect(html).toContain("no sending action or AI processing");
    const changed = render(
      <ConnectionScope
        connection={grant}
        provider={{ ...provider, credential_version: 5 }}
        collection={collection}
      />,
    );
    expect(changed).toContain("differs from this grant");
    expect(changed).not.toContain(provider.account_identity);
  });
  it("does not equate downloaded or successful imports with validated enrollment", () => {
    const scanning = render(<ConnectionFileList files={[file]} />);
    expect(scanning).toContain(
      "Validation and collection enrollment are still pending",
    );
    expect(scanning).not.toContain("View enrolled input");
    const enrolled = render(
      <ConnectionFileList
        files={[{ ...file, state: "ENROLLED", input_item_id: "input" }]}
      />,
    );
    expect(enrolled).toContain("View enrolled input in collection");
    const success = render(
      <ConnectionImportStatus job={{ ...job, state: "SUCCEEDED" }} />,
    );
    expect(success).toContain("rejected or no eligible files");
    expect(render(<ConnectionFileList files={[]} />)).toContain(
      "baseline-only import",
    );
  });
  it("shows cancellation/uncertain outcomes and actionable backend failures", () => {
    expect(
      render(<ConnectionImportStatus job={{ ...job, state: "CANCELLED" }} />),
    ).toContain("Previously stored files or enrolled inputs may remain");
    expect(
      render(
        <ConnectionImportStatus job={{ ...job, state: "NEEDS_ATTENTION" }} />,
      ),
    ).toContain("not silently replayed");
    expect(failureMessage("CONNECTION_STATE_CONFLICT")).toContain("Refresh");
    expect(failureMessage("SOURCE_STORAGE_UNCERTAIN")).toContain(
      "no blind source replay",
    );
    expect(failureMessage("CONNECTION_POLICY_CHANGED")).toContain(
      "new reviewed grant",
    );
  });
});
