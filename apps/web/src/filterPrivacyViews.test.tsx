import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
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
afterEach(() => vi.unstubAllGlobals());

describe("saved-filter actions are unavailable before processing consent or export capture", () => {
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
