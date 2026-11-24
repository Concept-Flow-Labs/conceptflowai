import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { GraphBuilderPage } from "./GraphBuilderPage";

vi.mock("./App", () => ({
  useWorkspace: () => ({
    session: { user_id: "user", csrf_token: "synthetic" },
    workspace: { id: "workspace", role: "builder" },
    capabilities: {
      executable_node_types: [
        "logic.if",
        "logic.match",
        "logic.merge",
        "python.function",
      ],
      features: { ai_planning: false, connectors: false, custom_python: true },
      limits: { graph_max_nodes: 100 },
    },
  }),
}));

describe("new graph workflow", () => {
  it("shows the canvas and branching controls before creating a saved draft", () => {
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/app/builder"]}>
          <GraphBuilderPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(html).toContain("New workflow");
    expect(html).toContain("Available steps");
    expect(html).toContain("Conditional Node");
    expect(html).toContain("Multi-Conditions Node");
    expect(html).toContain("Merge Node");
    expect(html).toContain("Generate branching workflow");
    expect(html).toContain("AI Nodes require a dated OpenAI model");
    expect(html).toMatch(/<button class="button">Save draft<\/button>/);
    expect(html).toMatch(
      /<button[^>]*disabled[^>]*>Generate proposal<\/button>/,
    );
  });
});
