import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { FunctionWorkflowPage } from "./FunctionWorkflowPage";
import { PythonFunctionEditor } from "./PythonFunctionEditor";
import { applyCanvasOperations, addNodeOperations } from "./graphCommands";
import { blankWorkflow } from "./graph";

const context = vi.hoisted(() => ({
  workspace: { id: "workspace", role: "owner" },
  session: { user_id: "actor", csrf_token: "csrf" },
  capabilities: {
    features: {
      custom_python: true,
      ai_planning: false,
      json_triggers: false,
      schedules: false,
    },
  },
  setWorkspace: () => {},
}));
vi.mock("./App", () => ({ useWorkspace: () => context }));
const definition = applyCanvasOperations(
  blankWorkflow("functions", "Typed function"),
  addNodeOperations(
    blankWorkflow("functions", "Typed function"),
    "python.function",
    "main",
  ),
);
function render(kind: "workflow" | "inspector", archived = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  client.setQueryData(["workflow", "workflow"], {
    id: "workflow",
    workspace_id: "workspace",
    owner_user_id: "actor",
    name: "Typed function",
    published_revision: 1,
    lifecycle_state: archived ? "ARCHIVED" : "ACTIVE",
    lifecycle_version: 1,
    lifecycle_etag: '"1"',
  });
  client.setQueryData(["draft", "workflow"], {
    etag: '"draft-token"',
    value: { definition, draft_edit_token: "draft-token" },
  });
  client.setQueryData(["revision", "workflow", 1], {
    revision: 1,
    definition,
    definition_hash: "d".repeat(64),
    execution_hash: "e".repeat(64),
    execution_available: true,
  });
  client.setQueryData(["validation", "workflow", "draft-token"], {
    valid: false,
    publishable: false,
    issues: [
      {
        code: "PYTHON_SANDBOX_UNAVAILABLE",
        path: "/runtime",
        message: "Configure the isolated runner.",
      },
    ],
  });
  client.setQueryData(["function-runs", "workflow"], []);
  const html = renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        {kind === "workflow" ? (
          <FunctionWorkflowPage workflowId="workflow" />
        ) : (
          <PythonFunctionEditor
            node={definition.nodes[0]}
            workflowId="workflow"
            draftToken="draft-token"
            saved
            disabled={false}
            onApply={() => {}}
            onDirty={() => {}}
            onGeneratedApply={async () => {}}
          />
        )}
      </MemoryRouter>
    </QueryClientProvider>,
  );
  client.clear();
  return html;
}
beforeEach(() => {
  context.capabilities.features.custom_python = true;
});
describe("function authoring and admission views", () => {
  it("keeps Run disabled without a matching current preflight, even for an installed revision", () => {
    const html = render("workflow");
    expect(html).toContain("Typed function");
    expect(html).toContain("Configure the isolated runner.");
    expect(html).toMatch(/disabled="">Run validated version/);
    expect(html).toContain("Validate before Run");
    expect(html).toContain("Manual typed runs are available");
  });
  it("blocks publication and manual starts for archived workflows", () => {
    const html = render("workflow", true);
    expect(html).toMatch(/disabled="">Publish saved draft/);
    expect(html).toMatch(/disabled="">Validate before Run/);
    expect(html).toMatch(/disabled="">Run validated version/);
    expect(html).toContain("archived");
  });
  it("allows manual source authoring while generation is unconfigured and requires explicit review", () => {
    const html = render("inspector");
    expect(html).toContain("What should this function do?");
    expect(html).toContain("Advanced: source and explicit review");
    expect(html).toContain("Source is not approved");
    expect(html).toMatch(/disabled="">Approve reviewed source/);
    expect(html).toContain(
      "AI generation requires an operator-configured planning provider",
    );
    expect(html).toContain("Add field");
    expect(html).toContain("Root value type");
  });
});
