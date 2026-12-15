import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FunctionWorkflowPage } from "./FunctionWorkflowPage";
import { FunctionGeneration, LivePythonPreview } from "./FunctionGeneration";
import { PythonFunctionEditor } from "./PythonFunctionEditor";
import { AiSettingsPage, resolveAiSettings } from "./AiSettings";
import { applyCanvasOperations, addNodeOperations } from "./graphCommands";
import { blankWorkflow } from "./graph";
import type { PlanningProvider } from "./planning";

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
const provider: PlanningProvider = {
  id: "hosted",
  label: "Configured provider",
  models: [{ id: "standard", label: "Standard model" }],
  external_processing: true,
  structured_output: true,
  streaming: true,
};
function render(
  kind: "workflow" | "inspector" | "card" | "settings",
  archived = false,
  providers: PlanningProvider[] = [],
  requirements = "",
  previousQuestion = false,
  source = "",
) {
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
    deletion_etag: '"1:2026-11-19T11:00:00.000000+00:00"',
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
  client.setQueryData(["planning-providers", "workspace"], providers);
  if (previousQuestion) {
    vi.stubGlobal("window", {
      sessionStorage: { getItem: () => "older-action-job" },
    });
    client.setQueryData(["python-generation", "older-action-job"], {
      value: {
        id: "older-action-job",
        state: "SUCCEEDED",
        result: {
          kind: "clarification",
          summary: "Please supply your input and output schemas.",
          questions: [{ id: "schema", label: "What is the input schema?" }],
          blockers: [],
        },
      },
    });
  }
  const html = renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        {kind === "workflow" ? (
          <FunctionWorkflowPage workflowId="workflow" />
        ) : kind === "card" ? (
          <FunctionGeneration
            node={{
              ...definition.nodes[0],
              config: { ...definition.nodes[0].config, source },
            }}
            workflowId="workflow"
            draftToken="draft-token"
            saved
            requirements={requirements}
            onRequirements={() => {}}
            saveDraft={async () => "saved-token"}
            saveReviewDraft={async () => "saved-token"}
            disabled={false}
            ai={{
              ...resolveAiSettings(providers, {
                provider: "hosted",
                model: "standard",
                external: true,
              }),
              blocker: providers.length ? "" : "No AI provider is enabled",
            }}
            autoGenerate={false}
            onApplyProposal={async () => {}}
            onBusy={() => {}}
            onCodeEditing={() => {}}
            onActivity={() => {}}
            onAutomaticSettled={() => {}}
            onShowSettings={() => {}}
          />
        ) : kind === "settings" ? (
          <AiSettingsPage />
        ) : (
          <PythonFunctionEditor
            node={{
              ...definition.nodes[0],
              config: { ...definition.nodes[0].config, source },
            }}
            workflowId=""
            disabled={false}
            onApply={() => {}}
            onDirty={() => {}}
            onShowCode={() => {}}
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
  context.capabilities.features.ai_planning = false;
});
afterEach(() => vi.unstubAllGlobals());
describe("function authoring and admission views", () => {
  it("shows incoming Python as plain text and waits for the first chunk", () => {
    expect(renderToStaticMarkup(<LivePythonPreview />)).toContain(
      "Waiting for source",
    );
    const preview = renderToStaticMarkup(
      <LivePythonPreview source={'def main(x):\n    return "<x>"'} />,
    );
    expect(preview).toContain("&lt;x&gt;");
    expect(preview).toMatch(/<pre[^>]+aria-label="Live Python preview"/);
    expect(preview.toLowerCase()).toContain('tabindex="0"');
  });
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
  it("shows requirements and editable Python in the Action with approval in settings", () => {
    const inspector = render("inspector");
    const card = render("card");
    expect(card).toContain("Requirements");
    expect(card).toContain("Schemas, approval &amp; testing");
    expect(card).toContain('id="action-source-main"');
    expect(card).toMatch(/disabled="">Review &amp; save with AI/);
    expect(card).toMatch(/disabled="">Generate function/);
    expect(inspector).toContain("Edit Python on canvas");
    expect(inspector).toMatch(
      /<textarea[^>]+id="function-source-main"[^>]+readonly=""/i,
    );
    expect(inspector).toContain("Generated function");
    expect(inspector).toContain("Test this Action");
    expect(inspector).toContain("Source is not approved");
    expect(inspector).toMatch(/disabled="">Approve reviewed source/);
  });
  it("shows saved generated code as editable plain text inside the canvas Action", () => {
    const source = 'def main(inputs):\n    return "<result>"\n';
    const html = render("card", false, [provider], "", false, source);
    const editor = html.match(
      /<textarea[^>]+id="action-source-main"[^>]*>[^<]*<\/textarea>/,
    )?.[0];
    expect(editor).toContain("&lt;result&gt;");
    expect(editor).not.toContain("readonly");
    expect(html).toContain("action-python-editor");
  });
  it("enables an isolated test with unsaved, unapproved source", () => {
    const source = "def main(inputs):\n    return inputs\n";
    const html = render("inspector", false, [], "", false, source);
    expect(html).toContain(
      '<button type="button" class="button button-secondary">Test function</button>',
    );
    expect(html).not.toContain("Save the draft before testing");
  });
  it("enables generation with requirements and globally configured AI", () => {
    const html = render(
      "card",
      false,
      [provider],
      "Transform the incoming value.",
    );
    expect(html).toContain("Transform the incoming value.");
    expect(html).not.toMatch(/disabled="">Generate function/);
    expect(html).not.toContain("<select");
  });
  it("offers generation again when an older Action asked for schemas", () => {
    const html = render(
      "card",
      false,
      [provider],
      "Transform the incoming value.",
      true,
    );
    expect(html).toContain(
      "Generate again to infer the input and output schemas.",
    );
    expect(html).not.toContain("What is the input schema?");
    expect(html).not.toContain("Please supply your input and output schemas.");
    expect(html).not.toMatch(/disabled="">Generate function/);
  });
  it("puts provider and model selection and external consent in global settings", () => {
    context.capabilities.features.ai_planning = true;
    const html = render("settings", false, [provider]);
    expect(html).toContain('<option value="hosted" selected="">');
    expect(html).toContain('<option value="standard" selected="">');
    expect(html).toContain(
      '<label class="consent"><input type="checkbox"/><span>Allow this provider',
    );
  });
  it("alerts in global settings when the app has no provider", () => {
    const html = render("settings");
    expect(html).toContain("No AI provider is enabled");
    expect(html).toContain('role="alert"');
  });
  it("requires a global selection for multiple models and scopes consent to the selected provider", () => {
    const multi = {
      ...provider,
      models: [...provider.models, { id: "other", label: "Other" }],
    };
    expect(
      resolveAiSettings([multi], { provider: "", model: "", external: false })
        .model,
    ).toBeUndefined();
    const alternate = { ...provider, id: "alternate" };
    const selected = resolveAiSettings([provider, alternate], {
      provider: "alternate",
      model: "standard",
      external: true,
    });
    expect(selected.provider).toBe(alternate);
    expect(selected.allowExternal).toBe(true);
    expect(
      resolveAiSettings([alternate], {
        provider: "hosted",
        model: "standard",
        external: true,
      }).allowExternal,
    ).toBe(false);
  });
});
