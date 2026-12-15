import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import type { FunctionCheck } from "./functionSchemas";
import { activeRun } from "./api";
import { planningCanApply, type PlanningJob } from "./planning";

export function functionHistoryPollingInterval(
  runs: readonly { state: string }[] | undefined,
): number | false {
  return runs?.some((run) => activeRun(run.state)) ? 2000 : false;
}

export function functionGenerationCommand(value: {
  workflowId: string;
  nodeId: string;
  draftToken: string;
  unsavedDefinition?: WorkflowDefinition;
  provider: string;
  model: string;
  prompt: string;
  allowExternalProcessing: boolean;
  reviewSource?: string;
}) {
  return {
    purpose:
      value.reviewSource === undefined
        ? ("python_function" as const)
        : ("python_source_review" as const),
    node_id: value.nodeId,
    ...(value.unsavedDefinition
      ? { unsaved_definition: value.unsavedDefinition }
      : { workflow_id: value.workflowId, draft_edit_token: value.draftToken }),
    provider: value.provider,
    model: value.model,
    prompt: value.prompt,
    allow_external_processing: value.allowExternalProcessing,
    ...(value.reviewSource === undefined
      ? {}
      : { review_source: value.reviewSource }),
  };
}

export function functionReviewSource(job: PlanningJob | undefined, id: string) {
  const operation = job?.result?.proposal?.operations[0];
  if (
    operation?.op === "update_node_config" &&
    operation.node_id === id &&
    operation.changes &&
    typeof operation.changes === "object" &&
    "source" in operation.changes &&
    typeof operation.changes.source === "string"
  ) {
    return operation.changes.source;
  }
  return null;
}

export function functionProposalCurrent(
  job: PlanningJob | undefined,
  draftToken: string | null,
  now = Date.now(),
) {
  return (
    !!job &&
    job.result?.proposal?.draft_edit_token === draftToken &&
    planningCanApply(job, now)
  );
}

export async function reviewedSourceHash(
  source: string,
  current: () => string,
  digest: (source: string) => Promise<string>,
): Promise<string | null> {
  const hash = await digest(source);
  return current() === source ? hash : null;
}

export function functionPreflightKey(
  workflowId: string,
  revision: number | undefined,
  executionHash: string | undefined,
  draftToken: string | undefined,
  inputs: Record<string, unknown>,
): string {
  return JSON.stringify([
    workflowId,
    revision,
    executionHash,
    draftToken,
    inputs,
  ]);
}
export function functionPreflightCurrent(
  check: { key: string; result: FunctionCheck } | undefined,
  key: string,
  executionHash: string | undefined,
): boolean {
  return (
    !!executionHash &&
    check?.key === key &&
    check.result.valid === true &&
    check.result.issues.length === 0 &&
    check.result.issue_count === 0 &&
    check.result.execution_hash === executionHash
  );
}
