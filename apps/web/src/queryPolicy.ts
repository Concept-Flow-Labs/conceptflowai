import { activeRun, ApiError } from "./api";

export function draftNeedsReload(
  tokenChanged: boolean,
  ...errors: unknown[]
): boolean {
  return (
    tokenChanged ||
    errors.some((error) => error instanceof ApiError && error.status === 409)
  );
}

export function runHistoryKey(workflowId: string | undefined, limit: number) {
  return ["runs", workflowId, { limit }] as const;
}

export function stepPollingInterval(
  runState: string | undefined,
  steps: readonly { state: string }[] | undefined,
  failed = false,
): number | false {
  if (failed) return false;
  const settled = new Set(["SUCCEEDED", "FAILED", "CANCELLED"]);
  return !runState ||
    activeRun(runState) ||
    !steps ||
    steps.some((step) => !settled.has(step.state))
    ? 1500
    : false;
}

export function createCompletionScope() {
  let generation = 0;
  return {
    invalidate() {
      generation += 1;
    },
    capture() {
      const started = generation;
      return () => started === generation;
    },
  };
}
