import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import golden from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import { PlanningPage } from "./PlanningPage";
import { WorkflowPortability } from "./WorkflowPortability";

vi.mock("./App", () => ({
  useWorkspace: () => ({
    workspace: { id: "workspace", role: "builder" },
    session: { user_id: "actor", csrf_token: "synthetic-csrf" },
    capabilities: {
      features: { ai_planning: true },
      model_providers: ["remote"],
      limits: { upload_max_bytes: 26214400 },
    },
    setWorkspace: () => undefined,
  }),
}));

const provider = {
  id: "remote",
  label: "Configured provider",
  external_processing: true,
  structured_output: true,
  streaming: true,
  models: [{ id: "model", label: "Pinned model" }],
};
function rendered(
  node: ReactNode,
  client = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  }),
) {
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/app/plans?workflow=saved"]}>
        {node}
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
function planningContext(filtered: boolean, providers = true) {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  const definition = structuredClone(golden) as Record<string, unknown> & {
    nodes: { type: string }[];
  };
  if (filtered) definition.nodes.push({ type: "table.filter" });
  client.setQueryData(["workflow", "saved"], {
    workspace_id: "workspace",
    lifecycle_state: "ACTIVE",
    name: "Saved report",
  });
  client.setQueryData(["draft", "saved"], {
    value: { definition, draft_edit_token: "token" },
    etag: '"token"',
  });
  client.setQueryData(["planning-history", "workspace"], []);
  if (providers)
    client.setQueryData(["planning-providers", "workspace"], [provider]);
  return client;
}
afterEach(() => vi.unstubAllGlobals());

describe("saved-filter actions are unavailable before processing consent or export capture", () => {
  it("shows the graph route and hides the entire request/consent form for filtered context", () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    const html = rendered(<PlanningPage />, planningContext(true));
    expect(html).toContain("Saved filter values stay outside model context");
    expect(html).toContain('href="/app/workflows/saved/build"');
    expect(html).not.toContain('aria-label="Workflow planning request"');
    expect(html).not.toContain("Allow this context to be processed");
    expect(html).not.toContain("Prepare a proposal");
    fetcher.mock.calls.forEach(([path]) =>
      expect(String(path)).not.toContain("/planning/jobs"),
    );
  });
  it("does not wait for provider metadata before explaining the filtered-context restriction", () => {
    const html = rendered(<PlanningPage />, planningContext(true, false));
    expect(html).toContain("Edit this workflow&#x27;s filters in the graph");
    expect(html).not.toContain("Loading configured planning models");
    expect(html).not.toContain("Allow this context to be processed");
  });
  it("keeps unfiltered planning and its processing consent available for new v5 filter proposals", () => {
    const html = rendered(<PlanningPage />, planningContext(false));
    expect(html).toContain('aria-label="Workflow planning request"');
    expect(html).toContain("Allow this context to be processed");
    expect(html).toContain("Prepare a proposal");
    expect(html).not.toContain(
      "Saved filter values stay outside model context",
    );
  });
  it("disables saved filtered duplication and explains the privacy boundary before capture", () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    const html = rendered(
      <WorkflowPortability
        source={{ workflowId: "saved", name: "Saved report", filtered: true }}
      />,
    );
    expect(html).toContain(
      "AI editing, export and new duplication are unavailable",
    );
    expect(html).toMatch(
      /<button[^>]*disabled=""[^>]*>Duplicate saved draft<\/button>/,
    );
    fetcher.mock.calls.forEach(([path]) =>
      expect(String(path)).not.toContain("/export"),
    );
  });
  it("keeps duplication available for unfiltered saved drafts", () => {
    const html = rendered(
      <WorkflowPortability
        source={{ workflowId: "saved", name: "Saved report", filtered: false }}
      />,
    );
    expect(html).toContain("Copy the saved server draft");
    expect(html).toContain("Duplicate saved draft");
    expect(html).not.toMatch(
      /<button[^>]*disabled=""[^>]*>Duplicate saved draft<\/button>/,
    );
  });
});
