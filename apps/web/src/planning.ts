import type { components, paths } from "./generated/api";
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
