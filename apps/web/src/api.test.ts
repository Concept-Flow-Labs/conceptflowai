import { afterEach, describe, expect, it, vi } from "vitest";
import golden from "../../../packages/workflow-schema/fixtures/sales-report.valid.json";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import {
  activeRun,
  ApiError,
  commandIdentity,
  mutate,
  mutationHeaders,
  parseValidation,
  readIssues,
  reportArtifact,
  request,
  reportMetricStep,
  errorLocation,
  sha256,
  uploadHeaders,
  validateFile,
  type Step,
} from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("safe API requests", () => {
  it("explains an unavailable calculation contract without implying an automatic upgrade", () => {
    expect(new ApiError(422, "UNSUPPORTED_NODE_VERSION").message).toBe(
      "This step version is not registered. Reload available steps and review the draft.",
    );
  });
  it("provides recovery steps when the planning worker rejects the captured context", () => {
    const error = new ApiError(400, "PLANNING_CONTEXT_CHANGED");
    expect(error.message).toContain(
      "Start a new request from the current draft",
    );
    expect(error.message).toContain("restart the local app or planning worker");
  });
  it("keeps cookie auth same-origin, disables caching and preserves exact ETags", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ id: "resource" }), {
        headers: {
          ETag: '"opaque-token"',
          "Content-Type": "application/json",
        },
      }),
    );
    vi.stubGlobal("fetch", fetcher);
    expect(await request("/api/v1/workflows/id/draft")).toEqual({
      value: { id: "resource" },
      etag: '"opaque-token"',
    });
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/workflows/id/draft",
      expect.objectContaining({
        credentials: "same-origin",
        cache: "no-store",
      }),
    );
  });
  it("never sends application credentials to an arbitrary URL", async () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    await expect(request("https://example.com/private")).rejects.toThrow(
      "local application route",
    );
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("accepts a successful no-content logout without parsing JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(null, { status: 204 })),
    );
    await expect(mutate<void>("/api/v1/auth/logout", "csrf")).resolves.toEqual({
      value: undefined,
      etag: null,
    });
  });
  it("uses safe known errors and ignores sensitive server detail strings", async () => {
    expect.assertions(3);
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            error: {
              code: "DRAFT_CONFLICT",
              message: "private database credentials",
            },
          }),
          { status: 409 },
        ),
      ),
    );
    try {
      await request("/api/v1/workflows/id/draft");
    } catch (error) {
      expect(error).toBeInstanceOf(ApiError);
      expect((error as Error).message).toContain("another session");
      expect((error as Error).message).not.toContain("private database");
    }
  });
  it("treats HTML proxy failures as safe unavailable errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          new Response("<html>private upstream</html>", { status: 502 }),
        ),
    );
    await expect(request("/api/v1/workspaces")).rejects.toMatchObject({
      code: "DEPENDENCY_UNAVAILABLE",
    });
  });
  it("translates network errors without exposing dependency URLs", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new Error("postgres://private")),
    );
    await expect(request("/api/v1/workspaces")).rejects.toMatchObject({
      code: "DEPENDENCY_UNAVAILABLE",
    });
  });
  it("posts exact JSON, CSRF, idempotency and concurrency headers", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetcher);
    await mutate(
      "/api/v1/workflows/id/draft",
      "csrf",
      { operations: [] },
      { method: "PATCH", token: '"draft-token"', key: "intent-1" },
    );
    const options = fetcher.mock.calls[0][1] as RequestInit;
    const headers = new Headers(options.headers);
    expect(headers.get("X-CSRF-Token")).toBe("csrf");
    expect(headers.get("If-Match")).toBe('"draft-token"');
    expect(headers.get("Idempotency-Key")).toBe("intent-1");
    expect(options.body).toBe('{"operations":[]}');
    expect(headers.has("Origin")).toBe(false);
  });
  it("does not place session cookies or tokens in authorization headers", () => {
    const headers = mutationHeaders("csrf");
    expect(headers.has("Cookie")).toBe(false);
    expect(headers.has("Authorization")).toBe(false);
  });
});

describe("uploads and historical results", () => {
  function chainedDefinition() {
    const definition = structuredClone(golden) as unknown as WorkflowDefinition;
    const first = definition.nodes.find((node) => node.id === "aggregate")!;
    first.id = "first_calculation";
    const second = structuredClone(first);
    second.id = "second_calculation";
    second.config.group_by = ["derived_group"];
    second.inputs.table_artifact = {
      source: "node",
      node_id: first.id,
      pointer: "/table_artifact",
    };
    const pdf = definition.nodes.find((node) => node.id === "pdf")!;
    pdf.inputs.metrics = {
      source: "node",
      node_id: second.id,
      pointer: "/metrics",
    };
    definition.nodes = [
      second,
      pdf,
      first,
      ...definition.nodes.filter(
        (node) => ![first.id, "pdf"].includes(node.id),
      ),
    ];
    definition.edges = [
      { from: "parse", port: "success", to: first.id },
      { from: first.id, port: "success", to: second.id },
      { from: second.id, port: "success", to: "pdf" },
      { from: "pdf", port: "success", to: "download" },
    ];
    return definition;
  }
  it("selects metrics from the pinned PDF input producer with custom step IDs", () => {
    const definition = chainedDefinition();
    const step = (id: string, ordinal: number): Step => ({
      id,
      node_id: id,
      ordinal,
      state: "SUCCEEDED",
      attempts: 1,
      error_code: null,
      error_details: null,
      started_at: null,
      finished_at: null,
    });
    const first = step("first_calculation", 1);
    const final = step("second_calculation", 2);
    expect(reportMetricStep(definition, [final, first])).toBe(final);
    expect(reportMetricStep(definition, [first])).toBeUndefined();
  });
  it("renders only safe integer row/column locations and ignores unrelated error detail", () => {
    expect(errorLocation({ row: 4, column: 3, private_cell: 999 })).toBe(
      "Table row 4, column 3",
    );
    expect(errorLocation({ row: -1, column: Number.NaN })).toBe("");
  });
  it.each([
    { format: "csv", header_row: 1 },
    { format: "xlsx", sheet_name: "Sales", header_row: 3, physical_row: 4 },
  ])(
    "retains logical table coordinates for $format without inferring physical source rows",
    (source) => {
      expect(
        errorLocation({
          row: 2,
          column: 3,
          header_row: source.header_row,
          physical_row: source.physical_row ?? 0,
        }),
      ).toBe("Table row 2, column 3");
    },
  );
  it("computes the checksum of exact original bytes", async () => {
    expect(await sha256(new Blob(["abc"]))).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
  });
  it("removes only forbidden Content-Length from signed upload headers", () => {
    const headers = uploadHeaders({
      "Content-Length": "10",
      "Content-Type": "text/csv",
      "x-amz-checksum-sha256": "checksum",
    });
    expect(headers.has("Content-Length")).toBe(false);
    expect(headers.get("Content-Type")).toBe("text/csv");
    expect(headers.get("x-amz-checksum-sha256")).toBe("checksum");
  });
  it.each([
    ["x.pdf", 10, "CSV"],
    ["x.csv", 0, "empty"],
    ["x.csv", 1001, "smaller"],
  ])("validates %s before reserving storage", (name, size, message) => {
    expect(
      validateFile({ name: String(name), size: Number(size) }, 1000),
    ).toContain(message);
  });
  it("allows a correctly bounded CSV", () => {
    expect(validateFile({ name: "SALES.CSV", size: 1000 }, 1000)).toBeNull();
  });
});

describe("state and retry semantics", () => {
  it("reuses an idempotency key for unchanged uncertain commands", () => {
    const key = vi
      .fn()
      .mockReturnValueOnce("first")
      .mockReturnValueOnce("second");
    const first = commandIdentity(null, "same", key);
    expect(commandIdentity(first, "same", key)).toBe(first);
    expect(commandIdentity(first, "changed", key).key).toBe("second");
    expect(key).toHaveBeenCalledTimes(2);
  });
  it.each(["QUEUED", "RUNNING", "CANCEL_REQUESTED", "WAITING"])(
    "polls active state %s",
    (state) => expect(activeRun(state)).toBe(true),
  );
  it.each(["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"])(
    "stops polling terminal state %s",
    (state) => expect(activeRun(state)).toBe(false),
  );
  it("only exposes a completed report output", () => {
    expect(
      reportArtifact({ state: "RUNNING", outputs: { report: "id" } }),
    ).toBeNull();
    expect(
      reportArtifact({ state: "SUCCEEDED", outputs: { report: 10 } }),
    ).toBeNull();
    expect(
      reportArtifact({ state: "SUCCEEDED", outputs: { report: "id" } }),
    ).toBe("id");
  });
  it("checks untyped legacy validation responses before rendering", () => {
    expect(
      parseValidation({
        valid: true,
        publishable: false,
        issues: [
          {
            code: "NODE_IMPLEMENTATION_UNAVAILABLE",
            message: "Install a node.",
          },
        ],
      }).publishable,
    ).toBe(false);
    expect(() => parseValidation({ valid: "yes" })).toThrow(ApiError);
    expect(readIssues([{ code: "X" }, null, { message: "bad" }])).toHaveLength(
      1,
    );
  });
});
