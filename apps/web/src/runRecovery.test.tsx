import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import type { Run } from "./api";
import { RunRecovery } from "./RunRecovery";

vi.mock("./App", () => ({
  useWorkspace: () => ({ session: { csrf_token: "test" } }),
}));

function render(errorCode: string) {
  const timestamp = "2026-11-24T00:00:00Z";
  const run: Run = {
    id: "run",
    workspace_id: "workspace",
    workflow_id: "workflow",
    revision: 1,
    state: "FAILED",
    state_version: 8,
    execution_hash: "digest",
    error_code: errorCode,
    inputs: {},
    outputs: null,
    presentation: {},
    created_at: timestamp,
    started_at: timestamp,
    finished_at: timestamp,
    expires_at: timestamp,
  };
  return renderToStaticMarkup(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient()}>
        <RunRecovery run={run} token={'"8"'} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

describe("workflow recovery", () => {
  it("offers an explicit continuation and explains the reused snapshot", () => {
    const html = render("PYTHON_EXECUTION_FAILED");
    expect(html).toContain("Resume failed workflow");
    expect(html).toContain("original inputs and workflow version");
    expect(html).toContain("connector write still requires approval");
  });

  it("directs users to reconcile an uncertain write", () => {
    const html = render("CONNECTOR_OUTCOME_UNKNOWN");
    expect(html).toContain("Check the destination");
    expect(html).not.toContain("Resume failed workflow");
  });
});
