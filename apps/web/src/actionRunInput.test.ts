import { afterEach, describe, expect, it, vi } from "vitest";
import {
  actionInputQuery,
  actionTestPath,
  actionTestSource,
} from "./actionRunInput";

const source = { runId: "run-a", stepId: "step-a", nodeId: "action-a" };

afterEach(() => vi.unstubAllGlobals());

describe("Action input from a run", () => {
  it("passes only identifiers to the editor", () => {
    const url = new URL(
      actionTestPath("workflow-a", source),
      "https://localhost",
    );
    expect(url.pathname).toBe("/app/workflows/workflow-a/build");
    expect(actionTestSource(url.searchParams)).toEqual(source);
    expect(
      actionTestSource(new URLSearchParams({ runId: "run-a" })),
    ).toBeUndefined();
  });

  it.each(["null", "false", "0", "7.0", "[1,2]"])(
    "keeps the original JSON text %s",
    async (inputJson) => {
      const fetch = vi.fn().mockResolvedValue(
        Response.json({
          workflow_id: "workflow-a",
          node_id: "action-a",
          input_json: inputJson,
        }),
      );
      vi.stubGlobal("fetch", fetch);
      const options = actionInputQuery("viewer-a", "workflow-a", source);
      await expect(options.queryFn()).resolves.toBe(inputJson);
      expect(options.gcTime).toBe(0);
      expect(fetch).toHaveBeenCalledWith(
        "/api/v1/runs/run-a/steps/step-a/action-input",
        expect.objectContaining({ cache: "no-store" }),
      );
    },
  );

  it.each([
    { workflow_id: "workflow-b", node_id: "action-a" },
    { workflow_id: "workflow-a", node_id: "action-b" },
  ])("rejects input from a different workflow or Action", async (context) => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(Response.json({ ...context, input_json: "17" })),
    );
    await expect(
      actionInputQuery("viewer-a", "workflow-a", source).queryFn(),
    ).rejects.toThrow("This run input belongs to a different Action.");
  });
});
