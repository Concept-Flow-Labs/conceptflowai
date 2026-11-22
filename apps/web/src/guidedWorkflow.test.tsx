import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { GuidedWorkflowPage } from "./GuidedWorkflowPage";
import {
  approvedEndpoint,
  hasWorkflowName,
  inputExample,
} from "./guidedWorkflow";
import { valueIssues } from "./functionSchemas";

vi.mock("./App", () => ({
  useWorkspace: () => ({
    session: { user_id: "user", csrf_token: "synthetic" },
    workspace: { id: "workspace", role: "builder" },
    capabilities: {
      features: { connectors: true, custom_python: true },
      limits: { graph_max_nodes: 100 },
    },
  }),
}));

describe("guided workflow creation", () => {
  it("opens with the two node choices and saves without requiring a name", () => {
    const html = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={["/app/builder"]}>
          <GuidedWorkflowPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(html).toContain("Add connector node");
    expect(html).toContain("Add Action Node");
    expect(html).toContain("Save draft");
    expect(html).toContain("Concept Flow AI Bot");
    expect(html).not.toContain("Generate code");
    expect(html).not.toContain("Save and publish");
    expect(html).not.toContain("Run Workflow");
    expect(html).not.toContain("Create workflow");
    expect(hasWorkflowName("No Name - 12")).toBe(false);
    expect(hasWorkflowName("  Quarterly totals  ")).toBe(true);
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
