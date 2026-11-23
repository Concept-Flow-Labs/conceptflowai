import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { useWorkspace } from "./App";
import {
  ArchivedWorkflowNotice,
  LifecycleReview,
  WorkflowDeleteDialog,
  WorkflowEditorDetails,
  WorkflowLibraryCard,
} from "./WorkflowLifecycleViews";
import {
  WORKFLOW_FILTERS,
  canManageWorkflowLifecycle,
  deleteWorkflow,
  libraryEmptyTitle,
  libraryPath,
  libraryQueryKey,
  transitionWorkflow,
  workflowArchived,
  workflowFilter,
  workflowLifecycleChanged,
  workflowLifecycleIdentity,
  workflowMutable,
  workflowOwnerLabel,
  workflowPermissions,
  type LifecycleView,
  type WorkflowLibraryItem,
} from "./workflowLifecycle";

vi.mock("./App", () => ({ useWorkspace: vi.fn() }));

const workflow: WorkflowLibraryItem = {
  id: "10000000-0000-4000-8000-000000000001",
  workspace_id: "20000000-0000-4000-8000-000000000001",
  owner_user_id: "30000000-0000-4000-8000-000000000001",
  name: "Regional report",
  description: "Exact revenue figures with a private PDF.",
  published_revision: 3,
  created_at: "2026-11-19T10:00:00Z",
  updated_at: "2026-11-19T11:00:00Z",
  lifecycle_state: "ACTIVE",
  lifecycle_version: 1,
  lifecycle_etag: '"1"',
  deletion_etag: '"1:2026-11-19T11:00:00.000000+00:00"',
  archived_at: null,
  your_last_run: null,
  your_active_schedule_count: 0,
};
const archived: WorkflowLibraryItem = {
  ...workflow,
  lifecycle_state: "ARCHIVED",
  lifecycle_version: 2,
  lifecycle_etag: '"2"',
  archived_at: "2026-11-19T11:05:00Z",
};
const acknowledgement: LifecycleView = {
  workflow_id: workflow.id,
  workspace_id: workflow.workspace_id,
  lifecycle_state: "ARCHIVED",
  lifecycle_version: 2,
  lifecycle_etag: '"2"',
  archived_at: archived.archived_at,
  updated_at: "2026-11-19T11:05:00Z",
};

function cardHtml(
  item = workflow,
  actorId = workflow.owner_user_id,
  workspaceRole = "owner",
) {
  return renderToStaticMarkup(
    <MemoryRouter>
      <WorkflowLibraryCard
        workflow={item}
        actorId={actorId}
        workspaceRole={workspaceRole}
      />
    </MemoryRouter>,
  );
}

function editorDetailsHtml(
  item: WorkflowLibraryItem,
  actorId: string,
  role: string,
  fullscreen = false,
) {
  vi.mocked(useWorkspace).mockReturnValue({
    workspace: { id: item.workspace_id, role },
    session: { user_id: actorId, csrf_token: "fixture" },
  } as ReturnType<typeof useWorkspace>);
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <WorkflowEditorDetails
          workflow={item}
          busy={false}
          fullscreen={fullscreen}
        >
          {!fullscreen && (
            <label>
              Name <input defaultValue={item.name} />
            </label>
          )}
        </WorkflowEditorDetails>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
function reviewHtml(
  action: "archive" | "unarchive",
  pending = false,
  retry = false,
) {
  return renderToStaticMarkup(
    <LifecycleReview
      workflowName={workflow.name}
      action={action}
      pending={pending}
      retry={retry}
      onConfirm={vi.fn()}
      onCancel={vi.fn()}
    />,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("workflow deletion", () => {
  it("renders workflow details and lifecycle controls without a disclosure", () => {
    const html = editorDetailsHtml(workflow, workflow.owner_user_id, "owner");
    expect(html).toContain("<section");
    expect(html).toContain(">Workflow details</h2>");
    expect(html).toContain("<input");
    expect(html).toContain("Archive workflow");
    expect(html).toContain("Delete workflow");
    expect(html).not.toMatch(/<(details|summary)\b/);
  });

  it("shows the workflow actions above the fullscreen canvas for authorized roles", () => {
    const html = editorDetailsHtml(
      archived,
      archived.owner_user_id,
      "owner",
      true,
    );
    expect(html).toContain(">Workflow actions</h2>");
    expect(html).toContain("Restore workflow");
    expect(html).toContain("Delete workflow");
    expect(
      editorDetailsHtml(archived, archived.owner_user_id, "viewer", true),
    ).toBe("");
  });

  it("keeps workflow state changes and deletion in the editor for authorized roles", () => {
    for (const item of [workflow, archived]) {
      const actions =
        item === archived ? "Restore workflow" : "Archive workflow";
      expect(cardHtml(item)).not.toMatch(/(Archive|Restore|Delete) workflow/);
      for (const role of ["owner", "admin", "builder"]) {
        const html = editorDetailsHtml(item, item.owner_user_id, role);
        expect(html).toContain(actions);
        expect(html).toContain("Delete workflow");
      }
      const anotherBuilder = editorDetailsHtml(
        item,
        "another-member",
        "builder",
      );
      expect(anotherBuilder).toContain(actions);
      expect(anotherBuilder).not.toContain("Delete workflow");
      for (const role of ["viewer", "operator"]) {
        const details = editorDetailsHtml(item, item.owner_user_id, role);
        expect(details).toContain(">Workflow details</h2>");
        expect(details).not.toMatch(/(Archive|Restore|Delete) workflow/);
      }
    }
  });

  it("names the workflow and explains the irreversible action and run history", () => {
    const html = renderToStaticMarkup(
      <WorkflowDeleteDialog
        workflow={workflow}
        pending={false}
        error={null}
        refreshRequired={false}
        onConfirm={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(html).toContain("<dialog");
    expect(html).toContain(workflow.name);
    expect(html).toContain("You can’t undo this action");
    expect(html).toContain("existing run links and results remain available");
    expect(html).toContain('autofocus=""');
    expect(html).toContain("Delete permanently");
  });

  it("deletes with the reviewed ETag and CSRF token, without a body", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    await deleteWorkflow(workflow, "csrf-fixture");
    expect(fetch).toHaveBeenCalledOnce();
    const [path, options] = fetch.mock.calls[0]!;
    expect(path).toBe(`/api/v1/workflows/${workflow.id}`);
    expect(options.method).toBe("DELETE");
    expect(options.headers.get("If-Match")).toBe(workflow.deletion_etag);
    expect(options.headers.get("X-CSRF-Token")).toBe("csrf-fixture");
    expect(options.body).toBeUndefined();
  });
});

describe("private library filters and summary rendering", () => {
  it("validates every server filter and defaults unknown URL values to active", () => {
    expect(WORKFLOW_FILTERS).toEqual([
      "active",
      "draft",
      "unpublished",
      "published",
      "archived",
      "all",
    ]);
    for (const value of WORKFLOW_FILTERS)
      expect(workflowFilter(value)).toBe(value);
    for (const value of [
      null,
      "",
      "constructor",
      "__proto__",
      "ARCHIVED",
      "draft&state=all",
    ])
      expect(workflowFilter(value)).toBe("active");
  });
  it("keeps actor, workspace and filter caches separate", () => {
    const key = libraryQueryKey("workspace", "actor", "active");
    expect(key).toEqual(["library", "workspace", "actor", "active"]);
    expect(libraryQueryKey("other", "actor", "active")).not.toEqual(key);
    expect(libraryQueryKey("workspace", "other", "active")).not.toEqual(key);
    expect(libraryQueryKey("workspace", "actor", "archived")).not.toEqual(key);
  });
  it("sends state and bounded cursor together so filtering happens on the server", () => {
    expect(libraryPath("workspace", "published")).toBe(
      "/api/v1/workspaces/workspace/workflows?limit=50&state=published",
    );
    expect(libraryPath("w/space", "archived", "before&other=true")).toBe(
      "/api/v1/workspaces/w%2Fspace/workflows?limit=50&state=archived&before=before%26other%3Dtrue",
    );
  });
  it("never calls a filtered empty page the whole library's first workflow", () => {
    expect(libraryEmptyTitle("all", "")).toBe(
      "Your first workflow starts here",
    );
    expect(libraryEmptyTitle("archived", "")).toBe("No archived workflows");
    expect(libraryEmptyTitle("published", "")).toBe("No published workflows");
    expect(libraryEmptyTitle("active", "")).toBe("No active workflows");
    expect(libraryEmptyTitle("draft", "")).toBe("No draft workflows");
    expect(libraryEmptyTitle("all", "regional")).toBe(
      "No matching loaded workflows",
    );
  });
  it("shows only safe owner labels", () => {
    expect(workflowOwnerLabel("actor", "actor")).toBe("You");
    expect(workflowOwnerLabel("different-actor", "actor")).toBe(
      "Workspace member",
    );
    const html = cardHtml(workflow, "different-actor");
    expect(html).toContain("Workspace member");
    expect(html).not.toContain(workflow.owner_user_id);
    expect(html).not.toContain("@example");
  });
  it("makes absent run and zero schedule summaries explicitly actor scoped", () => {
    const html = cardHtml();
    expect(html).toContain("Your last run");
    expect(html).toContain("No runs by you");
    expect(html).toContain("Your active schedules");
    expect(html).toContain("<dd>0</dd>");
    expect(html).not.toContain("No active schedules");
  });
  it("links the actor's last run independently from the workflow link and action", () => {
    const last = {
      id: "private-run-reference",
      state: "SUCCEEDED",
      revision: 2,
      created_at: "2026-11-19T10:05:00Z",
      finished_at: "2026-11-19T10:06:00Z",
    };
    const html = cardHtml({
      ...workflow,
      your_last_run: last,
      your_active_schedule_count: 2,
    });
    expect(html).toContain(`/app/workflows/${workflow.id}`);
    expect(html).toContain("/app/runs/private-run-reference");
    expect(html).toContain("Version 2");
    expect(html).toContain("<dd>2</dd>");
    expect(html).toContain("<article");
    const links = Array.from(html.matchAll(/<a\b[^>]*>([\s\S]*?)<\/a>/g));
    expect(links.length).toBe(3);
    for (const link of links) expect(link[1]).not.toContain("<button");
  });
  it.each(["owner", "admin", "builder"])(
    "links an active draft and a published workflow directly to their editable draft for %s",
    (role) => {
      for (const revision of [null, 3]) {
        const html = cardHtml(
          { ...workflow, published_revision: revision },
          "other-member",
          role,
        );
        expect(html).toContain(`href="/app/workflows/${workflow.id}/build"`);
        expect(html).toContain(`aria-label="Edit ${workflow.name}"`);
        expect(html).toContain(">Edit</a>");
        expect(html).toContain(`href="/app/workflows/${workflow.id}"`);
      }
    },
  );
  it.each(["operator", "viewer"])(
    "keeps workflow details available to %s without offering draft edits",
    (role) => {
      const html = cardHtml(workflow, workflow.owner_user_id, role);
      expect(html).toContain(`href="/app/workflows/${workflow.id}"`);
      expect(html).not.toContain("/build");
    },
  );
  it("keeps a published archived workflow visibly archived with its published version", () => {
    const html = cardHtml(archived);
    expect(html).toContain(">archived</span>");
    expect(html).toContain("Version 3");
    expect(html).toContain(`href="/app/workflows/${workflow.id}/build"`);
    expect(html).toContain(`aria-label="Open ${workflow.name}"`);
    expect(html).toContain(">Open</a>");
    expect(cardHtml(archived, archived.owner_user_id, "viewer")).not.toContain(
      "/build",
    );
    expect(html).not.toContain(">published</span>");
  });
  it("escapes authored workflow names in card links and review headings", () => {
    const name = '<img src=x onerror="bad">';
    expect(cardHtml({ ...workflow, name })).not.toContain("<img src=x");
    expect(cardHtml({ ...workflow, name })).toContain("&lt;img");
    const html = renderToStaticMarkup(
      <LifecycleReview
        workflowName={name}
        action="archive"
        pending={false}
        retry={false}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(html).not.toContain("<img src=x");
  });
});

describe("archive policy and permissions", () => {
  it("fails closed for missing and unknown lifecycle state", () => {
    expect(workflowMutable(workflow)).toBe(true);
    expect(workflowArchived(archived)).toBe(true);
    for (const item of [
      undefined,
      null,
      {},
      { lifecycle_state: "archived" },
      { lifecycle_state: "UNKNOWN" },
      "ACTIVE",
    ]) {
      expect(workflowMutable(item)).toBe(false);
      expect(workflowArchived(item)).toBe(false);
    }
    expect(workflowMutable(archived)).toBe(false);
    expect(workflowArchived(workflow)).toBe(false);
  });
  it("restricts lifecycle changes to editable roles", () => {
    for (const role of ["owner", "admin", "builder"])
      expect(canManageWorkflowLifecycle(role)).toBe(true);
    for (const role of ["operator", "viewer", "", "constructor", "OWNER"])
      expect(canManageWorkflowLifecycle(role)).toBe(false);
  });
  it("explains archive consequences without an extra irreversible-deletion checkbox", () => {
    const html = reviewHtml("archive");
    expect(html).toContain("read-only");
    expect(html).toContain("New runs are blocked");
    expect(html).toContain("existing runs continue");
    expect(html).toContain("history is retained");
    expect(html).not.toContain('type="checkbox"');
    expect(html).toContain('tabindex="-1"');
  });
  it("explains restoration without promising schedule activation", () => {
    const html = reviewHtml("unarchive");
    expect(html).toContain("schedules stay paused");
    expect(html).toContain("separate review and activation");
    expect(html).toContain("Restore workflow");
    expect(html).not.toContain("Resume all schedules");
  });
  it("locks confirm and cancel only while the selected state request is pending", () => {
    const html = reviewHtml("archive", true);
    expect(html.match(/disabled=""/g)).toHaveLength(2);
    expect(html).toContain("Saving state…");
    expect(reviewHtml("archive", false, true)).toContain("Retry state change");
    expect(reviewHtml("archive", false, true)).toContain(
      "Start another review",
    );
  });
  it("retains run history without promising every archived workflow can export", () => {
    const html = renderToStaticMarkup(<ArchivedWorkflowNotice />);
    expect(html).toContain("saved definition is read-only");
    expect(html).toContain("Existing runs can finish");
    expect(html).toContain("run history is retained");
    expect(html).not.toContain("exports remain available");
    expect(html).toContain("Restoring leaves its schedules paused");
  });
  it("denies archived and missing-state edits or new runs for every role", () => {
    for (const role of [
      "owner",
      "admin",
      "builder",
      "operator",
      "viewer",
      "unknown",
    ]) {
      expect(workflowPermissions(role, archived)).toEqual({
        canEdit: false,
        canRun: false,
      });
      expect(workflowPermissions(role, undefined)).toEqual({
        canEdit: false,
        canRun: false,
      });
    }
  });
  it("retains active edit/run role distinctions", () => {
    for (const role of ["owner", "admin", "builder"])
      expect(workflowPermissions(role, workflow)).toEqual({
        canEdit: true,
        canRun: true,
      });
    expect(workflowPermissions("operator", workflow)).toEqual({
      canEdit: false,
      canRun: true,
    });
    for (const role of ["viewer", "unknown"])
      expect(workflowPermissions(role, workflow)).toEqual({
        canEdit: false,
        canRun: false,
      });
  });
});

describe("captured lifecycle requests and replay boundaries", () => {
  it("reuses exact actor, workflow, action and state request identity", () => {
    const first = workflowLifecycleIdentity(
      null,
      "actor",
      "workflow",
      "archive",
      '"1"',
    );
    expect(
      workflowLifecycleIdentity(first, "actor", "workflow", "archive", '"1"'),
    ).toEqual(first);
    for (const [actor, id, action, token] of [
      ["other", "workflow", "archive", '"1"'],
      ["actor", "other", "archive", '"1"'],
      ["actor", "workflow", "unarchive", '"1"'],
      ["actor", "workflow", "archive", '"2"'],
    ] as const)
      expect(
        workflowLifecycleIdentity(first, actor, id, action, token).key,
      ).not.toBe(first.key);
  });
  it("sends no body and uses the lifecycle token rather than a draft token", async () => {
    const fetcher = vi.fn().mockResolvedValue(Response.json(acknowledgement));
    vi.stubGlobal("fetch", fetcher);
    expect(
      await transitionWorkflow(
        workflow.id,
        "archive",
        "csrf",
        '"1"',
        "stable-key",
      ),
    ).toEqual(acknowledgement);
    const [path, options] = fetcher.mock.calls[0] as [string, RequestInit];
    expect(path).toBe(`/api/v1/workflows/${workflow.id}/archive`);
    expect(options.method).toBe("POST");
    expect(options.body).toBeUndefined();
    const headers = new Headers(options.headers);
    expect(headers.get("If-Match")).toBe('"1"');
    expect(headers.get("Idempotency-Key")).toBe("stable-key");
    expect(headers.get("X-CSRF-Token")).toBe("csrf");
  });
  it("preserves the exact request after an unknown response", async () => {
    const fetcher = vi
      .fn()
      .mockRejectedValueOnce(new Error("lost response"))
      .mockResolvedValueOnce(Response.json(acknowledgement));
    vi.stubGlobal("fetch", fetcher);
    const intent = workflowLifecycleIdentity(
      null,
      "actor",
      workflow.id,
      "archive",
      '"1"',
    );
    await expect(
      transitionWorkflow(workflow.id, "archive", "csrf", '"1"', intent.key),
    ).rejects.toMatchObject({ code: "DEPENDENCY_UNAVAILABLE" });
    const retry = workflowLifecycleIdentity(
      intent,
      "actor",
      workflow.id,
      "archive",
      '"1"',
    );
    await transitionWorkflow(workflow.id, "archive", "csrf", '"1"', retry.key);
    expect(fetcher.mock.calls[0][0]).toBe(fetcher.mock.calls[1][0]);
    expect(fetcher.mock.calls[0][1].body).toBe(fetcher.mock.calls[1][1].body);
    expect(
      new Headers(fetcher.mock.calls[0][1].headers).get("Idempotency-Key"),
    ).toBe(
      new Headers(fetcher.mock.calls[1][1].headers).get("Idempotency-Key"),
    );
  });
  it("keeps original acknowledgements separate from authoritative current state", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(Response.json(acknowledgement)),
    );
    const original = await transitionWorkflow(
      workflow.id,
      "archive",
      "csrf",
      '"1"',
      "old-key",
    );
    expect(original.lifecycle_state).toBe("ARCHIVED");
    const current = {
      ...workflow,
      lifecycle_version: 3,
      lifecycle_etag: '"3"',
    };
    expect(workflowMutable(current)).toBe(true);
    expect(current.lifecycle_version).not.toBe(original.lifecycle_version);
  });
  it("requires renewed review for lifecycle conflicts and refreshes archive authority errors", () => {
    expect(
      workflowLifecycleChanged(
        new ApiError(409, "WORKFLOW_LIFECYCLE_CONFLICT"),
      ),
    ).toBe(true);
    expect(
      workflowLifecycleChanged(new ApiError(409, "WORKFLOW_ARCHIVED")),
    ).toBe(true);
    expect(
      workflowLifecycleChanged(new ApiError(0, "DEPENDENCY_UNAVAILABLE")),
    ).toBe(false);
    expect(workflowLifecycleChanged(new Error("WORKFLOW_ARCHIVED"))).toBe(
      false,
    );
  });
});
