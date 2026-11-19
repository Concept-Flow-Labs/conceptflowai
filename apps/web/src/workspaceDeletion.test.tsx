import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import type { ReactNode } from "react";
import { failureMessage } from "./api";
import {
  canReviewWorkspaceDeletion,
  deletionCanRequest,
  deletionCount,
  deletionPending,
  deletionReviewKey,
  workspaceIsFenced,
  type WorkspaceDeletion,
  type WorkspaceDeletionPlan,
} from "./workspaceDeletion";
import {
  BackupRetentionNotice,
  DeletionConsequences,
  DeletionCountTable,
  DeletionPlanSummary,
  DeletionStatusSummary,
  WorkspaceDeletionBanner,
} from "./WorkspaceDeletionViews";
import { WorkspaceDeletionPage } from "./WorkspaceDeletionPage";
const plan: WorkspaceDeletionPlan = {
  workspace_id: "workspace",
  workspace_name: "Synthetic workspace",
  lifecycle_state: "ACTIVE",
  lifecycle_version: 2,
  policy_version: "workspace-deletion-fence-v1",
  record_counts: { workflows: 3, artifacts: 8 },
  active_work: { runs: 1, planning_jobs: 1 },
  artifact_pin_count: 2,
  uncertain_effects: 1,
  max_upload_capability_expires_at: "2026-11-19T12:05:00Z",
  max_worker_deadline_at: "2026-11-19T12:10:00Z",
  download_capability_max_seconds: 300,
  observed_at: "2026-11-19T12:00:00Z",
  outstanding_max_capability_expiry: "2026-11-19T12:10:00Z",
  plan_hash: "a".repeat(64),
  request_enabled: true,
  backup_retention_notice:
    "Encrypted backups follow the operator retention schedule; no automatic erasure is claimed.",
};
const status: WorkspaceDeletion = {
  id: "request",
  workspace_id: "workspace",
  owner_user_id: "owner",
  generation: "generation",
  policy_version: plan.policy_version,
  state: "FENCED",
  phase: "AWAITING_OPERATOR",
  state_version: 1,
  plan_hash: plan.plan_hash,
  requested_at: "2026-11-19T12:01:00Z",
  not_before: "2026-11-19T12:10:00Z",
  backup_retention_notice: plan.backup_retention_notice,
};
function render(node: ReactNode) {
  return renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);
}

describe("owner-only reviewed deletion request safeguards", () => {
  it("restricts owner controls and fences deleting workspace content routes", () => {
    expect(canReviewWorkspaceDeletion("owner")).toBe(true);
    for (const role of [
      "admin",
      "builder",
      "operator",
      "viewer",
      "",
      "constructor",
    ])
      expect(canReviewWorkspaceDeletion(role)).toBe(false);
    expect(workspaceIsFenced("DELETING")).toBe(true);
    expect(workspaceIsFenced("ACTIVE")).toBe(false);
    expect(workspaceIsFenced(undefined)).toBe(false);
  });
  it("requires literal DELETE, current exact lifecycle ETag, enabled ACTIVE plan and matching review acknowledgement", () => {
    const key = deletionReviewKey(plan, '"2"');
    expect(deletionCanRequest(plan, '"2"', null, "DELETE", key)).toBe(true);
    for (const text of ["delete", "DELETE ", " DELETE", "", "DELETE\n"])
      expect(deletionCanRequest(plan, '"2"', null, text, key)).toBe(false);
    for (const etag of [null, '"1"', "2", 'W/"2"'])
      expect(
        deletionCanRequest(
          plan,
          etag,
          null,
          "DELETE",
          deletionReviewKey(plan, etag),
        ),
      ).toBe(false);
    expect(deletionCanRequest(plan, '"2"', status, "DELETE", key)).toBe(false);
    expect(deletionCanRequest(plan, '"2"', null, "DELETE", "")).toBe(false);
    expect(
      deletionCanRequest(
        { ...plan, request_enabled: false },
        '"2"',
        null,
        "DELETE",
        key,
      ),
    ).toBe(false);
    expect(
      deletionCanRequest(
        { ...plan, lifecycle_state: "DELETING" },
        '"2"',
        null,
        "DELETE",
        key,
      ),
    ).toBe(false);
    expect(
      deletionCanRequest(
        { ...plan, plan_hash: "bad" },
        '"2"',
        null,
        "DELETE",
        key,
      ),
    ).toBe(false);
  });
  it("resets review scope on workspace, plan/hash, lifecycle ETag, policy or retention/capability changes", () => {
    const key = deletionReviewKey(plan, '"2"');
    expect(deletionReviewKey(structuredClone(plan), '"2"')).toBe(key);
    expect(deletionReviewKey(plan, '"3"')).not.toBe(key);
    for (const change of [
      { workspace_id: "another" },
      { workspace_name: "Renamed" },
      { plan_hash: "b".repeat(64) },
      { lifecycle_version: 3 },
      { policy_version: "v2" },
      { request_enabled: false },
      { backup_retention_notice: "Changed retention" },
      { outstanding_max_capability_expiry: "2026-11-19T13:00:00Z" },
    ])
      expect(deletionReviewKey({ ...plan, ...change }, '"2"')).not.toBe(key);
  });
  it("polls unresolved deletion statuses without calling them physically complete", () => {
    expect(deletionPending(null)).toBe(false);
    expect(deletionPending(undefined)).toBe(false);
    for (const state of ["FENCED", "PURGING", "NEEDS_ATTENTION"])
      expect(deletionPending({ ...status, state })).toBe(true);
    expect(deletionPending({ ...status, state: "COMPLETED" })).toBe(false);
  });
});

describe("truthful deletion plan and retained status rendering", () => {
  it("renders retained owner status with no workspace listing, capabilities or workspace context", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["session"], {
      user_id: "owner",
      email: "owner@example.invalid",
      csrf_token: "fixture",
      expires_at: "2026-12-19T12:00:00Z",
    });
    client.setQueryData(["workspaces", "owner"], []);
    client.setQueryData(["workspace-deletion", "workspace"], {
      value: status,
      etag: '"1"',
    });
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/app/workspaces/workspace/deletion"]}>
          <Routes>
            <Route
              path="/app/workspaces/:workspaceId/deletion"
              element={<WorkspaceDeletionPage />}
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(html).toContain("Recorded deletion request");
    expect(html).toContain("awaiting operator completion");
    expect(html).not.toContain("Type DELETE");
    client.clear();
  });
  it("shows a disabled owner review on a fresh direct route without relying on workspace enumeration", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    client.setQueryData(["session"], {
      user_id: "owner",
      email: "owner@example.invalid",
      csrf_token: "fixture",
      expires_at: "2026-12-19T12:00:00Z",
    });
    client.setQueryData(["workspace-deletion", "workspace"], {
      value: null,
      etag: null,
    });
    client.setQueryData(["workspace-deletion-plan", "workspace"], {
      value: { ...plan, request_enabled: false },
      etag: '"2"',
    });
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/app/workspaces/workspace/deletion"]}>
          <Routes>
            <Route
              path="/app/workspaces/:workspaceId/deletion"
              element={<WorkspaceDeletionPage />}
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(html).toContain("Deletion review for Synthetic workspace");
    expect(html).toContain("Deletion requests are disabled");
    expect(html).toContain('<fieldset disabled="">');
    expect(html).not.toContain('checked=""');
    client.clear();
  });
  it("shows the exact target, observed counts, active work, pins, uncertain effects and capability bounds", () => {
    const html = render(<DeletionPlanSummary plan={plan} />);
    expect(html).toContain("Synthetic workspace");
    expect(html).toContain("Records observed in this plan");
    expect(html).toContain("Active work observed in this plan");
    expect(html).toContain("planning jobs");
    expect(html).toContain("Retained artifact pins");
    expect(html).toContain("Some external outcomes are uncertain");
    expect(html).toContain("2026-11-19 12:10:00 UTC");
    expect(html).toContain("300 seconds");
    expect(html).toContain("do not revoke already issued signed URLs");
    expect(html).toContain(plan.backup_retention_notice);
  });
  it("makes irreversibility, cancellation limits and current operator-only completion explicit before confirmation", () => {
    const html = render(<DeletionConsequences />);
    expect(html).toContain('role="alert"');
    expect(html).toContain("no undo, cancellation or resume control");
    expect(html).toContain("already submitted may still complete");
    expect(html).toContain("signed upload/download URLs can remain usable");
    expect(html).toContain("FENCED / AWAITING_OPERATOR");
    expect(html).toContain("does not physically erase files");
  });
  it("keeps retained status independent of content links and provides no undo/resume/delete-again action", () => {
    const html = render(<DeletionStatusSummary status={status} />);
    expect(html).toContain("awaiting operator completion");
    expect(html).toContain("safety lower bound, not a completion deadline");
    expect(html).toContain("does not certify physical erasure");
    expect(html).toContain(status.generation);
    expect(html).not.toContain("<button");
    expect(html).not.toContain("href=");
    expect(html).not.toContain("Request deletion and fence");
    const completed = render(
      <DeletionStatusSummary
        status={{ ...status, state: "COMPLETED", phase: "COMPLETE" }}
      />,
    );
    expect(completed).toContain("does not certify physical erasure");
  });
  it("links the owner to a stable workspace-id status route and avoids unauthorized links for other members", () => {
    const owner = render(
      <WorkspaceDeletionBanner workspaceId="workspace" owner />,
    );
    expect(owner).toContain("/app/workspaces/workspace/deletion");
    expect(owner).toContain("Future work is fenced");
    const member = render(
      <WorkspaceDeletionBanner workspaceId="workspace" owner={false} />,
    );
    expect(member).toContain("Contact the workspace owner");
    expect(member).not.toContain("href=");
  });
  it("escapes server-provided labels/notices and never reports malformed or absent counts as verified zero", () => {
    const html = render(
      <DeletionCountTable
        title="Observed"
        counts={JSON.parse('{"<script>private</script>":5,"constructor":2}')}
      />,
    );
    expect(html).toContain("&lt;script&gt;private&lt;/script&gt;");
    expect(html).not.toContain("<script>");
    expect(html).toContain("constructor");
    expect(deletionCount(0)).toBe("0");
    for (const value of [-1, 1.5, Number.NaN, Number.POSITIVE_INFINITY])
      expect(deletionCount(value)).toBe("Not known");
    const empty = render(<DeletionCountTable title="Observed" counts={{}} />);
    expect(empty).toContain("No categories were reported");
    const retention = render(
      <BackupRetentionNotice notice="<script>not executed</script>" />,
    );
    expect(retention).not.toContain("<script>");
    expect(retention).toContain("&lt;script&gt;");
    expect(render(<BackupRetentionNotice notice="" />)).toContain(
      "No backup retention period was supplied",
    );
  });
  it("maps disabled/stale/owner-required errors without exposing backend detail", () => {
    expect(failureMessage("DELETION_PLAN_CHANGED")).toContain(
      "confirm the current scope again",
    );
    expect(failureMessage("WORKSPACE_DELETION_DISABLED")).toContain(
      "Owner preview and retained status",
    );
    expect(failureMessage("WORKSPACE_OWNER_REQUIRED")).toContain(
      "Only the workspace owner",
    );
  });
});
