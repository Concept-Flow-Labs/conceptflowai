import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import {
  createCompletionScope,
  runHistoryKey,
  stepPollingInterval,
  draftNeedsReload,
} from "./queryPolicy";
import { ApiError } from "./api";

describe("run query consistency", () => {
  it("requires reload after a stale publish even while cached tokens still match", () => {
    expect(
      draftNeedsReload(false, null, new ApiError(409, "DRAFT_CONFLICT")),
    ).toBe(true);
    expect(draftNeedsReload(false, null, null)).toBe(false);
    expect(
      draftNeedsReload(false, new ApiError(503, "DEPENDENCY_UNAVAILABLE")),
    ).toBe(false);
  });
  it("does not satisfy the full history request with a fresh ten-row editor cache", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { staleTime: 10_000 } },
    });
    client.setQueryData(
      runHistoryKey("workflow", 10),
      Array(10).fill("recent"),
    );
    const loadHistory = vi.fn().mockResolvedValue(Array(100).fill("history"));
    const history = await client.fetchQuery({
      queryKey: runHistoryKey("workflow", 100),
      queryFn: loadHistory,
    });
    expect(history).toHaveLength(100);
    expect(loadHistory).toHaveBeenCalledOnce();
    expect(client.getQueryData(runHistoryKey("workflow", 10))).toHaveLength(10);
    await client.invalidateQueries({ queryKey: ["runs", "workflow"] });
    expect(
      client.getQueryState(runHistoryKey("workflow", 10))?.isInvalidated,
    ).toBe(true);
    expect(
      client.getQueryState(runHistoryKey("workflow", 100))?.isInvalidated,
    ).toBe(true);
    client.clear();
  });

  it("keeps fetching unfinished steps after a fast run completes between polls", () => {
    const beforeCompletion = [{ state: "RUNNING" }, { state: "PENDING" }];
    expect(stepPollingInterval("RUNNING", beforeCompletion)).toBe(1500);
    expect(stepPollingInterval("SUCCEEDED", beforeCompletion)).toBe(1500);
    expect(
      stepPollingInterval("SUCCEEDED", [
        { state: "SUCCEEDED" },
        { state: "SUCCEEDED" },
      ]),
    ).toBe(false);
  });

  it("waits for a final cancelled/failed step snapshot and allows explicit failure retry", () => {
    expect(stepPollingInterval("CANCELLED", [{ state: "RUNNING" }])).toBe(1500);
    expect(
      stepPollingInterval("CANCELLED", [
        { state: "SUCCEEDED" },
        { state: "CANCELLED" },
      ]),
    ).toBe(false);
    expect(stepPollingInterval("FAILED", [{ state: "FAILED" }])).toBe(false);
    expect(stepPollingInterval("SUCCEEDED", undefined)).toBe(1500);
    expect(stepPollingInterval("RUNNING", undefined, true)).toBe(false);
  });
});

describe("late command completion", () => {
  it.each(["workspace switch", "route navigation", "page unmount"])(
    "does not redirect after %s while a command is pending",
    async () => {
      const scope = createCompletionScope();
      const isCurrent = scope.capture();
      const navigate = vi.fn();
      let finish!: () => void;
      const pending = new Promise<void>((resolve) => {
        finish = resolve;
      }).then(() => {
        if (isCurrent()) navigate("accepted-resource");
      });
      scope.invalidate();
      finish();
      await pending;
      expect(navigate).not.toHaveBeenCalled();
    },
  );

  it("permits completion on the active page without reactivating old commands on return", () => {
    const scope = createCompletionScope();
    const oldCompletion = scope.capture();
    scope.invalidate();
    const currentCompletion = scope.capture();
    expect(currentCompletion()).toBe(true);
    expect(oldCompletion()).toBe(false);
    scope.invalidate();
    expect(currentCompletion()).toBe(false);
  });
});
