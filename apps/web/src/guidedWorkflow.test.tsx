import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { GuidedWorkflowPage } from "./GuidedWorkflowPage";
import { blankWorkflow, graphIssues } from "./graph";
import { addNodeOperations, applyCanvasOperations } from "./graphCommands";
import {
  approvedEndpoint,
  guidedConnectionOperations,
  inputExample,
  nodeReady,
} from "./guidedWorkflow";
import { valueIssues } from "./functionSchemas";

const { features } = vi.hoisted(() => ({
  features: { connectors: true, custom_python: true },
}));

vi.mock("./App", () => ({
  useWorkspace: () => ({
    session: { user_id: "user", csrf_token: "synthetic" },
    workspace: { id: "workspace", role: "builder" },
    capabilities: {
      executable_node_types: ["ai.analyze"],
      features,
      limits: { graph_max_nodes: 100 },
    },
  }),
}));

function renderDraft(definition: WorkflowDefinition, publishable = false) {
  const workflowId = "guided-draft";
  const client = new QueryClient();
  client.setQueryData(["workflow", workflowId], {
    workspace_id: "workspace",
    lifecycle_state: "ACTIVE",
  });
  client.setQueryData(["draft", workflowId], {
    value: { definition, workflow_id: workflowId, draft_edit_token: "token" },
    etag: '"token"',
  });
  client.setQueryData(["guided-validation", workflowId, "token"], {
    publishable,
    token: "token",
    issues: [],
  });
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/app/builder/${workflowId}`]}>
        <Routes>
          <Route
            path="/app/builder/:workflowId"
            element={<GuidedWorkflowPage />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("guided workflow creation", () => {
  it("opens with the node choices and saves without requiring a name", () => {
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/app/builder"]}>
          <GuidedWorkflowPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(html).toContain("Add connector node");
    expect(html).toContain("Add Action Node");
    expect(html).toMatch(
      /<button[^>]*draggable="true"[^>]*>Add AI Node<\/button>/,
    );
    expect(html).toContain("Save draft");
    expect(html).toContain("Open graph editor");
    expect(html).toContain('aria-label="Workflow canvas"');
    expect(html).toContain("Full screen");
    expect(html).toContain("Concept Flow AI Bot");
    expect(html).not.toContain("Generate code");
    expect(html).not.toContain("Save and publish");
    expect(html).not.toContain("Run Workflow");
    expect(html).not.toContain("Create workflow");
  });

  it("offers the graph editor for a saved draft with connectors disabled", () => {
    features.connectors = false;
    try {
      const html = renderDraft(blankWorkflow("wf_guided", "Workflow"));
      expect(html).toMatch(
        /<button[^>]*disabled[^>]*>Add connector node<\/button>/,
      );
      expect(html).toMatch(/<button\b[^>]*>Open graph editor<\/button>/);
      expect(html).not.toMatch(
        /<button[^>]*disabled[^>]*>Open graph editor<\/button>/,
      );
    } finally {
      features.connectors = true;
    }
  });

  it("configures instructions and connects the text result to the next step", () => {
    const blank = blankWorkflow("wf_guided", "Workflow");
    const draft = applyCanvasOperations(
      blank,
      addNodeOperations(blank, "ai.analyze", "ai"),
    );
    expect(renderDraft(draft)).toContain("Save AI Node");
    expect(nodeReady(draft, draft.nodes[0])).toBe(false);
    expect(draft.input_schema.required).toEqual(["text"]);
    const instructions = "Find the main point.";
    const saved = applyCanvasOperations(draft, [
      { op: "update_node_config", node_id: "ai", changes: { instructions } },
    ]);
    expect(nodeReady(saved, saved.nodes[0])).toBe(true);
    expect(graphIssues(saved)).toEqual([]);
    const chained = applyCanvasOperations(
      saved,
      addNodeOperations(saved, "ai.analyze", "second"),
    );
    expect(chained.nodes[1].inputs.value).toEqual({
      source: "node",
      node_id: "ai",
      pointer: "/value",
    });
    expect(chained.nodes[1].config.input_schema).toEqual({ type: "string" });
    expect(chained.policy.max_ai_tokens).toBe(2048);
    expect(chained.outputs.result).toEqual({
      source: "node",
      node_id: "second",
      pointer: "/value",
    });
  });

  it("allows a validated draft to publish with its assigned name", () => {
    const blank = blankWorkflow("wf_guided", "No Name - 12");
    const definition = applyCanvasOperations(blank, [
      ...addNodeOperations(blank, "python.function", "action"),
      {
        op: "update_node_config",
        node_id: "action",
        changes: {
          source: "def main(inputs):\n    return inputs\n",
          approved_source_hash: "a".repeat(64),
        },
      },
    ]);

    expect(renderDraft(definition)).not.toContain("Save and publish");
    const html = renderDraft(definition, true);
    expect(html).toContain('value="No Name - 12"');
    expect(html).toMatch(/<button[^>]*>Save and publish<\/button>/);
    expect(html).not.toMatch(/<button[^>]*disabled[^>]*>Save and publish/);
  });

  it("offers to save generated Python before running an optional test", () => {
    const blank = blankWorkflow("wf_guided", "Workflow");
    const definition = applyCanvasOperations(blank, [
      ...addNodeOperations(blank, "python.function", "action"),
      {
        op: "update_node_config",
        node_id: "action",
        changes: { source: 'def main():\n    return "<tag>"\n' },
      },
    ]);
    const html = renderDraft(definition);

    expect(html).toContain('aria-label="Workflow canvas"');
    expect(html).not.toContain("Step list");
    expect(html).toContain("Review Action");
    expect(html).toContain("Generated Python code");
    expect(html).toContain(
      "<code>def main():\n    return &quot;&lt;tag&gt;&quot;",
    );
    expect(html).toMatch(/<button class="button">Save node<\/button>/);
    expect(html).toContain(
      "<details><summary>Test Action (optional)</summary>",
    );
    expect(html).toContain("Test input (JSON)");
  });

  it("reconnecting a configured connector preserves its URL binding", () => {
    const blank = blankWorkflow("wf_guided", "Workflow");
    const action = applyCanvasOperations(
      blank,
      addNodeOperations(blank, "python.function", "action"),
    );
    const connector = applyCanvasOperations(
      action,
      addNodeOperations(action, "connector.operation", "connector"),
    );
    const unlinked = applyCanvasOperations(connector, [
      {
        op: "disconnect_control",
        from_node_id: "action",
        to_node_id: "connector",
        port: "success",
      },
      {
        op: "set_binding",
        node_id: "connector",
        input_name: "value",
        binding: { source: "literal", value: { path: "/data" } },
      },
    ]);
    const linked = applyCanvasOperations(
      unlinked,
      guidedConnectionOperations(unlinked, {
        source: "action",
        target: "connector",
        sourceHandle: "value",
        targetHandle: "value",
      }),
    );
    expect(linked.edges).toEqual([
      { from: "action", to: "connector", port: "success" },
    ]);
    expect(linked.nodes[1].inputs.value).toEqual({
      source: "literal",
      value: { path: "/data" },
    });
  });

  it("accepts only the exact HTTPS endpoint approved by the selected account", () => {
    const scope = {
      base_url: "https://example.test",
      allowed_resource_ids: { path: ["/data"] },
    };
    expect(approvedEndpoint("https://example.test/data", scope)).toBe("/data");
    expect(
      approvedEndpoint("https://example.test/data?token=x", scope),
    ).toBeUndefined();
    expect(
      approvedEndpoint("https://example.test/elsewhere", scope),
    ).toBeUndefined();
    expect(
      approvedEndpoint("https://elsewhere.test/data", scope),
    ).toBeUndefined();
  });

  it("shows an example that satisfies nested required inputs and constraints", () => {
    const schema = {
      type: "object",
      properties: {
        rows: {
          type: "array",
          items: { type: "integer", minimum: 2, maximum: 4 },
          minItems: 1,
        },
        enabled: { type: "boolean", const: false },
        region: { type: "string", enum: ["north", "south"] },
      },
      additionalProperties: false,
      required: ["rows", "enabled", "region"],
    };
    expect(valueIssues(schema, JSON.parse(inputExample(schema)!))).toEqual([]);
  });
});
