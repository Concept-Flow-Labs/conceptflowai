import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  JsonTriggers,
  triggerTransitionBody,
  type JsonTrigger,
} from "./JsonTriggers";
import { mutate } from "./api";

const context = vi.hoisted(() => ({
  workspace: { id: "workspace", role: "owner" },
  session: { user_id: "owner", csrf_token: "test-csrf" },
  capabilities: { features: { json_triggers: true, schedules: true } },
}));
vi.mock("./App", () => ({ useWorkspace: () => context }));

const trigger: JsonTrigger = {
  id: "trigger",
  workspace_id: "workspace",
  owner_user_id: "owner",
  workflow_id: "workflow",
  revision: 2,
  name: "Daily transformation",
  kind: "timer",
  definition_hash: "d".repeat(64),
  execution_hash: "e".repeat(64),
  input_schema_hash: "i".repeat(64),
  scope_hash: "s".repeat(64),
  inputs: { amount: 0 },
  recurrence: { kind: "daily", timezone: "Europe/Berlin", local_time: "09:00" },
  state: "PAUSED",
  state_version: 1,
  next_due_at: null,
  authorized_at: null,
  error_code: null,
  run_timeout_seconds: 30,
  max_active_runs: 2,
  max_artifact_bytes: 1024,
  misfire_grace_seconds: 300,
  created_at: "2026-11-20T12:00:00Z",
  updated_at: "2026-11-20T12:00:00Z",
};
function render(rows: JsonTrigger[] = [], disabled = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(
    ["json-triggers", "workspace", "owner", "workflow"],
    rows,
  );
  client.setQueryData(
    [
      "json-trigger-preview",
      "workspace",
      "owner",
      "trigger",
      1,
      "s".repeat(64),
    ],
    { occurrences: ["2026-11-21T08:00:00Z"] },
  );
  const result = renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <JsonTriggers
          workflowId="workflow"
          revision={2}
          executionHash={"e".repeat(64)}
          inputSchema={{
            type: "object",
            properties: {},
            required: [],
            additionalProperties: false,
          }}
          initialInputs={{}}
          disabled={disabled}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  client.clear();
  return result;
}
beforeEach(() => {
  context.workspace.role = "owner";
  context.capabilities.features.json_triggers = true;
  context.capabilities.features.schedules = true;
});
afterEach(() => vi.unstubAllGlobals());
describe("JSON workflow trigger controls", () => {
  it.each(["activate", "pause", "revoke"] as const)(
    "serializes %s according to the server's closed command contract",
    async (action) => {
      const fetcher = vi.fn().mockResolvedValue(
        new Response(JSON.stringify(trigger), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
      vi.stubGlobal("fetch", fetcher);
      await mutate(
        `/api/v1/triggers/trigger/${action}`,
        "test-csrf",
        triggerTransitionBody(action, trigger.scope_hash),
        { token: '"1"', key: "command-key" },
      );
      const options = fetcher.mock.calls[0][1] as RequestInit;
      expect(options.body).toBe(
        action === "activate"
          ? JSON.stringify({ scope_hash: trigger.scope_hash })
          : undefined,
      );
      expect(new Headers(options.headers).get("If-Match")).toBe('"1"');
      expect(new Headers(options.headers).get("Idempotency-Key")).toBe(
        "command-key",
      );
    },
  );
  it("requires explicit activation and displays pinned scope, saved inputs and preview", () => {
    const html = render([trigger]);
    expect(html).toContain("Create paused trigger");
    expect(html).toContain("version 2");
    expect(html).toContain("Review saved occurrence inputs");
    expect(html).toContain("&quot;amount&quot;: 0");
    expect(html).toContain("2026-11-21T08:00:00Z");
    expect(html).toMatch(/disabled="">Activate reviewed trigger/);
    expect(html).toContain("restoring leaves them paused");
    expect(html).not.toContain("One-time webhook token");
  });
  it("marks triggers pinned to an earlier publication", () => {
    expect(render([{ ...trigger, revision: 1 }])).toContain(
      "Earlier published version",
    );
  });
  it("offers pause and revocation for active triggers with an archived workflow", () => {
    const html = render([{ ...trigger, state: "ACTIVE" }], true);
    expect(html).toMatch(/class="button button-secondary">Pause/);
    expect(html).toContain("Revoke…");
    expect(html).toMatch(/disabled="">Activate reviewed trigger/);
    expect(html).not.toContain("Revoke permanently");
  });
  it("shows a feature-disabled notice while keeping typed manual starts understandable", () => {
    context.capabilities.features.json_triggers = false;
    const html = render();
    expect(html).toContain("Manual typed runs are available");
    expect(html).not.toContain("Create paused trigger");
  });
  it("hides owner controls from viewers", () => {
    context.workspace.role = "viewer";
    expect(render([trigger])).toBe("");
  });
  it("does not show activation or revocation controls for revoked triggers", () => {
    const html = render([
      { ...trigger, state: "REVOKED", kind: "webhook", recurrence: null },
    ]);
    expect(html).not.toContain("Activate reviewed trigger");
    expect(html).not.toContain("Revoke…");
    expect(html).not.toContain("Next planned occurrences");
  });
});
