import type { components, paths } from "./generated/api";
export type WorkspaceDeletionPlan =
  components["schemas"]["WorkspaceDeletionPlanView"];
export type WorkspaceDeletion = components["schemas"]["WorkspaceDeletionView"];
export type WorkspaceDeletionRequest = NonNullable<
  paths["/api/v1/workspaces/{workspace_id}/deletion"]["post"]["requestBody"]
>["content"]["application/json"];
export function canReviewWorkspaceDeletion(role: string): boolean {
  return role === "owner";
}
export function workspaceIsFenced(state: string | undefined): boolean {
  return state === "DELETING";
}
export function deletionReviewKey(
  plan: WorkspaceDeletionPlan,
  etag: string | null,
): string {
  return JSON.stringify([
    plan.workspace_id,
    plan.workspace_name,
    plan.plan_hash,
    etag,
    plan.lifecycle_version,
    plan.policy_version,
    plan.request_enabled,
    plan.backup_retention_notice,
    plan.outstanding_max_capability_expiry,
  ]);
}
export function deletionCanRequest(
  plan: WorkspaceDeletionPlan,
  etag: string | null,
  status: WorkspaceDeletion | null,
  confirmation: string,
  reviewed: string,
): boolean {
  return (
    plan.lifecycle_state === "ACTIVE" &&
    plan.request_enabled &&
    Number.isInteger(plan.lifecycle_version) &&
    plan.lifecycle_version > 0 &&
    etag === `"${plan.lifecycle_version}"` &&
    /^[0-9a-f]{64}$/.test(plan.plan_hash) &&
    status === null &&
    confirmation === "DELETE" &&
    reviewed === deletionReviewKey(plan, etag)
  );
}
export function deletionPending(
  status: WorkspaceDeletion | null | undefined,
): boolean {
  return !!status && status.state !== "COMPLETED";
}
export function deletionCount(value: number): string {
  return Number.isSafeInteger(value) && value >= 0
    ? value.toLocaleString("en-US")
    : "Not known";
}
export function deletionCountLabel(value: string): string {
  return value.replaceAll("_", " ");
}
