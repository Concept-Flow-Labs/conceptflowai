import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { DraftPreview } from "./DraftPreview";
import { GraphBuilderPage } from "./GraphBuilderPage";
import { blankWorkflow, createNode } from "./graph";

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
    expect(html).toContain("Describe a workflow or step");
    expect(html).not.toContain("Save the draft and finish any open step edits");
    expect(html).toContain("Add after a step");
    expect(html).toContain("Edit a step");
    expect(html).toContain(
      "AI Nodes require a model configured for workflow runs.",
    );
    expect(html).toMatch(/<button class="button">Save draft<\/button>/);
    expect(html).toMatch(
      /<button[^>]*disabled[^>]*>Generate proposal<\/button>/,
    );
  });
});

describe("partial draft preview", () => {
  it("offers a preview before a workflow has a saved ID", () => {
    const definition = blankWorkflow("wf_preview", "Preview");
    definition.entry_node_id = "first";
    definition.nodes = [createNode("python.function", "first")];
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <DraftPreview
            workflowId=""
            token=""
            definition={definition}
            canRunWholeDraft
            disabled={false}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(html).toContain("<summary>Test workflow</summary>");
    expect(html).toContain(
      '<button class="button button-secondary">Run preview</button>',
    );
  });

  it("blocks previews while an invalid edit is visible on the canvas", () => {
    const definition = blankWorkflow("wf_preview", "Preview");
    definition.nodes = [createNode("logic.if", "first")];
    definition.entry_node_id = "first";
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <DraftPreview
            workflowId=""
            token=""
            definition={definition}
            canRunWholeDraft
            disabled={false}
            hasPendingStepEdits
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(html).toContain(
      "Fix or discard the incomplete edit to run a preview.",
    );
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Run preview<\/button>/);
  });

  it("offers a reachable step when the whole draft is not ready", () => {
    const definition = blankWorkflow("wf_preview", "Preview");
    definition.entry_node_id = "first";
    definition.nodes = [
      { ...createNode("python.function", "first"), label: "First Action" },
      { ...createNode("python.function", "unwired"), label: "Unwired Action" },
    ];
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <DraftPreview
            workflowId="workflow"
            token="token"
            definition={definition}
            canRunWholeDraft={false}
            disabled={false}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(html).toContain("Preview scope");
    expect(html).toContain("Run through First Action");
    expect(html).not.toContain("Unwired Action");
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Run draft<\/button>/);
  });
});
