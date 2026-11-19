import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import type { components, paths } from "./generated/api";
import { orderedNodes } from "./graph";
import type { Capabilities } from "./api";
import type { SheetSelection } from "./spreadsheets";

export function planningArtifactContext(
  artifactId: string | null,
  selection?: SheetSelection,
) {
  return {
    artifact_id: artifactId,
    ...(selection
      ? { sheet_name: selection.sheetName, header_row: selection.headerRow }
      : {}),
  };
}

export type PlanningProvider = components["schemas"]["PlanningProviderView"];
export type PlanningQuestion = components["schemas"]["PlanningQuestion"];
export type PlanningResult = components["schemas"]["PlanningResultView"];
export type PlanningJob = components["schemas"]["PlanningJobView"];
export type PlanningApplied = components["schemas"]["AppliedPlanView"];
export type PlanningCreateRequest = NonNullable<
  paths["/api/v1/workspaces/{workspace_id}/planning/jobs"]["post"]["requestBody"]
>["content"]["application/json"];

export function planningActive(state: string): boolean {
  return state === "QUEUED" || state === "RUNNING";
}
export function planningCanApply(job: PlanningJob, now = Date.now()): boolean {
  return (
    job.state === "SUCCEEDED" &&
    job.result?.kind === "proposal" &&
    !!job.result.proposal &&
    !!job.result_hash &&
    job.result.blockers.length === 0 &&
    !job.applied_workflow_id &&
    Date.parse(job.retain_until) > now
  );
}
export function planningConsentRequired(
  provider: PlanningProvider | undefined,
): boolean {
  return provider?.external_processing === true;
}
export function planningContextKey(context: {
  provider: string | undefined;
  model: string;
  prompt: string;
  workflowId: string;
  draftEditToken: string | undefined;
  artifactId: string | null;
  columns: string[];
  sheetName?: string;
  headerRow?: number;
}): string {
  return JSON.stringify([
    context.provider,
    context.model,
    context.prompt,
    context.workflowId,
    context.draftEditToken,
    context.artifactId,
    context.columns,
    ...(context.sheetName !== undefined
      ? [context.sheetName, context.headerRow]
      : []),
  ]);
}
export function planningQuestionsReady(
  questions: PlanningQuestion[],
  answers: Record<string, string>,
): boolean {
  return (
    questions.length > 0 &&
    questions.some((question) => !!answers[question.id]?.trim()) &&
    questions.every((question) => {
      const value = answers[question.id] ?? "";
      return (
        (!question.required || !!value.trim()) &&
        (!value ||
          (value.length <= 1000 &&
            (!question.choices.length || question.choices.includes(value))))
      );
    })
  );
}
export function proposalSteps(result: PlanningResult): string[] {
  const definition = result.proposal?.definition as
    WorkflowDefinition | undefined;
  return definition ? orderedNodes(definition).map((node) => node.label) : [];
}
export function planningUsage(value: number | null | undefined): string {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value.toLocaleString()
    : "Not reported";
}

export function planningAvailable(capabilities: {
  features: Pick<Capabilities["features"], "ai_planning">;
  model_providers: Capabilities["model_providers"];
}): boolean {
  return (
    capabilities.features.ai_planning === true &&
    capabilities.model_providers.length > 0
  );
}
export function planningResultExpired(
  job: Pick<PlanningJob, "state" | "result" | "retain_until">,
  now = Date.now(),
): boolean {
  return (
    job.state === "SUCCEEDED" &&
    job.result === null &&
    Date.parse(job.retain_until) <= now
  );
}
