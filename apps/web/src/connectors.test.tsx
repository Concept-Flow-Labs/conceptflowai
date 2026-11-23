import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import {
  validateWorkflow,
  type WorkflowDefinition,
} from "@conceptflowai/workflow-schema";
import catalog from "../../../src/conceptflowai/connectors/assets/catalog.v1.json";
import corpus from "../../../packages/workflow-schema/fixtures/connector.v1.cases.json";
import { ConnectorsPage } from "./ConnectorsPage";
import {
  ConnectorEffectReview,
  ConnectorGrant,
  OperationDetails,
} from "./ConnectorViews";
import { ConnectorNodeEditor } from "./ConnectorNodeEditor";
import {
  connectorEffectsPolling,
  RunConnectorEffects,
} from "./RunConnectorEffects";
import {
  addNodeOperations,
  applyCanvasOperations,
  connectorConfigurationOperations,
  removeNodeOperations,
} from "./graphCommands";
import {
  applyGraphOperation,
  blankWorkflow,
  connectionOperations,
  diffGraph,
  graphIssues,
} from "./graph";
import { functionWorkflow, schemaValid } from "./functionSchemas";
import {
  connectorEffectCommand,
  connectorGrantCommand,
  connectorInputSchema,
  connectorReviewKey,
  connectorUsable,
  effectReviewKey,
  type ConnectorConnection,
  type ConnectorEffect,
  type ConnectorOperation,
} from "./connectors";
import type { ReactNode } from "react";

const context = vi.hoisted(() => ({
  workspace: { id: "workspace", role: "owner" },
  session: { user_id: "actor", csrf_token: "csrf" },
  capabilities: { features: { connectors: true } },
  setWorkspace: () => {},
}));
vi.mock("./App", () => ({ useWorkspace: () => context }));
const now = Date.parse("2026-11-20T12:00:00Z");
const grant: ConnectorConnection = {
  id: "550e8400-e29b-41d4-a716-446655440000",
  workspace_id: "workspace",
  owner_user_id: "actor",
  name: "Approved API",
  provider: "http",
  policy_id: "api",
  policy_hash: "p".repeat(64),
  permissions: {
    allowed_operations: ["http.get_json"],
    base_url: "https://api.example.test",
    allowed_resource_ids: { path: ["/contacts"] },
  },
  scope_hash: "s".repeat(64),
  credential_source: "operator",
  credential_version: 1,
  state: "DRAFT",
  state_version: 1,
  expires_at: "2099-11-20T12:00:00Z",
  authorized_at: null,
  error_code: null,
};
const effect: ConnectorEffect = {
  id: "effect",
  connection_id: grant.id,
  run_id: "run",
  node_id: "send",
  operation_id: "http.post_json",
  operation_version: 1,
  arguments: { path: "/contacts", body: { name: "Reviewed name" } },
  output_schema: {
    type: "object",
    properties: {},
    required: [],
    additionalProperties: false,
  },
  result_pointer: "",
  connection_version: 1,
  scope_hash: grant.scope_hash,
  policy_hash: grant.policy_hash,
  catalog_hash: "c".repeat(64),
  request_hash: "r".repeat(64),
  state: "WAITING_APPROVAL",
  state_version: 2,
  expires_at: "2099-11-20T12:00:00Z",
  approved_at: null,
  error_code: null,
};
function render(content: ReactNode, prepare?: (client: QueryClient) => void) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  prepare?.(client);
  const html = renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter>{content}</MemoryRouter>
    </QueryClientProvider>,
  );
  client.clear();
  return html;
}
function definition() {
  return structuredClone(corpus[0].document) as WorkflowDefinition;
}
describe("versioned connector authoring", () => {
  it("saves unbound connector drafts and preserves shared account aliases on one-node changes", () => {
    const before = definition();
    const unbound = applyCanvasOperations(
      before,
      connectorConfigurationOperations(
        before,
        "read",
        { operation_id: "http.get_json" },
        "",
      ),
    );
    expect(unbound.connection_bindings).toEqual({});
    expect(
      graphIssues(unbound).some(
        (issue) => issue.code === "CONNECTOR_CONNECTION_REQUIRED",
      ),
    ).toBe(true);
    const shared = definition();
    shared.nodes.push({ ...structuredClone(shared.nodes[0]), id: "other" });
    const next = "650e8400-e29b-41d4-a716-446655440000";
    const changed = applyCanvasOperations(
      shared,
      connectorConfigurationOperations(shared, "read", {}, next),
    );
    expect(changed.connection_bindings.account).toBe(grant.id);
    expect(changed.nodes[1].config.connection_alias).toBe("account");
    const alias = String(changed.nodes[0].config.connection_alias);
    expect(alias).not.toBe("account");
    expect(changed.connection_bindings[alias]).toBe(next);
    const cleared = applyCanvasOperations(
      shared,
      connectorConfigurationOperations(shared, "read", {}, ""),
    );
    expect(cleared.connection_bindings.account).toBe(grant.id);
    expect(
      cleared.connection_bindings[
        String(cleared.nodes[0].config.connection_alias)
      ],
    ).toBeUndefined();
  });
  it.each(catalog.operations)(
    "offers a closed typed default for $operation_id",
    (operation) => {
      const schema = connectorInputSchema(operation.input_schema);
      expect(schemaValid(schema)).toBe(true);
    },
  );
  it.each(corpus)("shares complete validation: $name", (entry) => {
    const result = validateWorkflow(entry.document);
    expect(result.valid).toBe(entry.valid);
    for (const code of entry.codes)
      expect(result.issues.some((issue) => issue.code === code)).toBe(true);
  });
  it("adds a connector JSON entry with explicit input schema, single attempt and action budget", () => {
    const before = blankWorkflow("workflow", "API");
    const value = applyCanvasOperations(
      before,
      addNodeOperations(before, "connector.operation", "read"),
    );
    expect(value.entry_node_id).toBe("read");
    expect(value.input_schema).toEqual(value.nodes[0].config.input_schema);
    expect(value.policy).toMatchObject({
      max_attempts: 1,
      max_external_actions: 10,
    });
    expect(functionWorkflow(value)).toBe(true);
    expect(
      graphIssues(value).some(
        (issue) => issue.code === "PYTHON_SOURCE_UNAPPROVED",
      ),
    ).toBe(false);
  });
  it("connects connector results into Python with schema compatibility", () => {
    const before = definition();
    const value = applyCanvasOperations(
      before,
      addNodeOperations(before, "python.function", "transform"),
    );
    expect(value.edges).toContainEqual({
      from: "read",
      to: "transform",
      port: "success",
    });
    expect(value.nodes[1].config.input_schema).toEqual(
      value.nodes[0].config.output_schema,
    );
    expect(functionWorkflow(value)).toBe(true);
    value.nodes[1].config.input_schema = { type: "string" };
    expect(() =>
      connectionOperations({ ...value, edges: [] }, "read", "transform"),
    ).toThrow("compatibility");
  });
  it("keeps report and JSON profiles separate", () => {
    const before = definition();
    expect(() => addNodeOperations(before, "file.read_csv", "csv")).toThrow(
      "separate workflows",
    );
  });
  it("edits bindings using canonical patches and removes unused bindings when deleting a node", () => {
    const before = definition();
    const changed = applyGraphOperation(before, {
      op: "set_connection_binding",
      alias: "account",
      connection_id: "650e8400-e29b-41d4-a716-446655440000",
    });
    expect(
      applyCanvasOperations(before, diffGraph(before, changed).operations),
    ).toEqual(changed);
    const removed = applyCanvasOperations(
      changed,
      removeNodeOperations(changed, "read"),
    );
    expect(removed.connection_bindings).toEqual({});
    expect(() =>
      applyGraphOperation(before, {
        op: "set_connection_binding",
        alias: "account",
        connection_id: "not-an-account",
      }),
    ).toThrow("valid account alias");
  });
  it("renders account/schema configuration without credential fields", () => {
    const value = definition();
    const html = render(
      <ConnectorNodeEditor
        node={value.nodes[0]}
        definition={value}
        disabled={false}
        onApply={() => {}}
        onDirty={() => {}}
      />,
      (client) => {
        client.setQueryData(["connector-catalog"], catalog);
        client.setQueryData(
          ["connector-connections", "workspace", "actor"],
          [{ ...grant, state: "ACTIVE" }],
        );
      },
    );
    expect(html).toContain("Connector argument schema");
    expect(html).toContain("Approved API");
    expect(html).toContain("Connector result schema");
    expect(html).not.toContain('type="password"');
  });
});
describe("account and exact external request review", () => {
  it("polls an initially empty active run until asynchronously prepared actions appear", () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    const key = ["connector-effects", "workspace", "actor", "run"];
    client.setQueryData(key, []);
    const initial = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <RunConnectorEffects
            runId="run"
            workspaceId="workspace"
            runState="RUNNING"
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(initial).toContain("No external actions have been prepared");
    expect(
      client.getQueryCache().find({ queryKey: key })?.options,
    ).toMatchObject({ refetchInterval: 1500 });
    client.setQueryData(key, [effect]);
    const prepared = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <RunConnectorEffects
            runId="run"
            workspaceId="workspace"
            runState="RUNNING"
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(prepared).toContain("Reviewed name");
    expect(connectorEffectsPolling("SUCCEEDED")).toBe(false);
    expect(connectorEffectsPolling("FAILED")).toBe(false);
    client.clear();
  });
  it("allows denying a staged action when execution is disabled", () => {
    const html = render(
      <ConnectorEffectReview effect={effect} approvalDisabled />,
    );
    expect(html).toMatch(/disabled="">Approve external action/);
    expect(html).not.toMatch(/disabled="">Deny action/);
  });
  it("pins reviewed activation to scope and state version", () => {
    expect(() => connectorGrantCommand(grant, "activate", "", now)).toThrow(
      "Review",
    );
    expect(
      connectorGrantCommand(grant, "activate", connectorReviewKey(grant), now),
    ).toEqual({ expected_version: 1, scope_hash: grant.scope_hash });
    expect(() =>
      connectorGrantCommand(
        { ...grant, state_version: 2 },
        "activate",
        connectorReviewKey(grant),
        now,
      ),
    ).toThrow("Review");
    expect(() =>
      connectorGrantCommand(
        { ...grant, expires_at: "2020-01-01T00:00:00Z" },
        "activate",
        connectorReviewKey(grant),
        now,
      ),
    ).toThrow("Review");
    expect(connectorGrantCommand(grant, "revoke", "", now)).toEqual({
      expected_version: 1,
      scope_hash: grant.scope_hash,
    });
  });
  it("pins approvals to exact request and refuses changed, expired or uncertain requests", () => {
    expect(() => connectorEffectCommand(effect, "approve", "", now)).toThrow(
      "Review",
    );
    expect(
      connectorEffectCommand(effect, "approve", effectReviewKey(effect), now),
    ).toEqual({ expected_version: 2, request_hash: effect.request_hash });
    for (const changed of [
      { ...effect, request_hash: "other" },
      { ...effect, state_version: 3 },
      { ...effect, state: "UNKNOWN" },
      { ...effect, expires_at: "2020-01-01T00:00:00Z" },
    ])
      expect(() =>
        connectorEffectCommand(
          changed,
          "approve",
          effectReviewKey(effect),
          now,
        ),
      ).toThrow("Review");
    expect(connectorEffectCommand(effect, "deny", "", now)).toEqual({
      expected_version: 2,
      request_hash: effect.request_hash,
    });
  });
  it("only admits matching active unexpired accounts", () => {
    expect(connectorUsable({ ...grant, state: "ACTIVE" }, "http", now)).toBe(
      true,
    );
    expect(connectorUsable(grant, "http", now)).toBe(false);
    expect(connectorUsable({ ...grant, state: "ACTIVE" }, "slack", now)).toBe(
      false,
    );
    expect(
      connectorUsable(
        { ...grant, state: "ACTIVE", expires_at: "invalid" },
        "http",
        now,
      ),
    ).toBe(false);
  });
  it("requires explicit unchecked review and shows exact destination/payload", () => {
    const html = render(
      <>
        <ConnectorGrant connection={grant} enabled />
        <ConnectorEffectReview effect={effect} />
      </>,
    );
    expect(html).toContain("https://api.example.test");
    expect(html).toContain("Reviewed name");
    expect(html).toMatch(/disabled=\"\">Activate account grant/);
    expect(html).toMatch(/disabled=\"\">Approve external action/);
    expect(html).not.toContain("dispatch_token");
    expect(html).not.toContain('checked=""');
  });
  it("explains uncertain writes without an approval/retry button", () => {
    const html = render(
      <ConnectorEffectReview effect={{ ...effect, state: "UNKNOWN" }} />,
    );
    expect(html).toContain("may have applied this action");
    expect(html).not.toContain("Approve external action");
    expect(html).toContain("will not be replayed automatically");
  });
  it("keeps catalog visible when broker policies fail", () => {
    const html = render(<ConnectorsPage />, (client) => {
      client.setQueryData(["connector-catalog"], catalog);
      client.setQueryData(["connector-connections", "workspace", "actor"], []);
      client.setQueryData(["connector-policies", "workspace", "actor"], []);
    });
    expect(html).toContain("20 provider families");
    expect(html).toContain("96 operations");
    expect(html).toContain("webhook.send_json");
    expect(html).toContain("sqlite.select");
    expect(html).toContain("mongodb.find");
    expect(html).toContain("redis.set");
    expect(html).toContain("slack.messages.create");
    expect(html).toContain("No account policies are configured");
  });
  it("shows capability limits, pagination, replay and official documentation", () => {
    const operation = catalog.operations.find(
      (value) => value.operation_id === "postgresql.update",
    ) as ConnectorOperation;
    const html = render(<OperationDetails operation={operation} />);
    expect(html).toContain("No arbitrary SQL");
    expect(html).toContain("primary-key equality");
    expect(html).toContain("automatically replayed");
    expect(html).toContain("Provider documentation");
  });
});
