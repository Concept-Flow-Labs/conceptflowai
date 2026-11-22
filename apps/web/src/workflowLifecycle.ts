import type { components } from "./generated/api";
import { ApiError, commandIdentity, mutate, type CommandIdentity } from "./api";

export type WorkflowFilter =
  "active" | "draft" | "unpublished" | "published" | "archived" | "all";
export const WORKFLOW_FILTERS: readonly WorkflowFilter[] = [
  "active",
  "draft",
  "unpublished",
  "published",
  "archived",
  "all",
];

export type WorkflowState = components["schemas"]["WorkflowView"];
export type WorkflowLibraryItem = components["schemas"]["WorkflowLibraryView"];
export type LifecycleView = components["schemas"]["LifecycleView"];

export interface WorkflowDeletionReceipt {
  workspaceId: string;
  actorId: string;
  name: string;
}

export function workflowFilter(value: string | null): WorkflowFilter {
  return WORKFLOW_FILTERS.find((filter) => filter === value) ?? "active";
}

export function libraryQueryKey(
  workspaceId: string,
  actorId: string,
  state: WorkflowFilter,
) {
  return ["library", workspaceId, actorId, state] as const;
}

export function libraryPath(
  workspaceId: string,
  state: WorkflowFilter,
  before?: string,
): string {
  const query = new URLSearchParams({ limit: "50", state });
  if (before) query.set("before", before);
  return `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/workflows?${query}`;
}

export function workflowArchived(workflow: unknown): boolean {
  return (
    typeof workflow === "object" &&
    workflow !== null &&
    "lifecycle_state" in workflow &&
    workflow.lifecycle_state === "ARCHIVED"
  );
}

export function workflowMutable(workflow: unknown): boolean {
  return (
    typeof workflow === "object" &&
    workflow !== null &&
    "lifecycle_state" in workflow &&
    workflow.lifecycle_state === "ACTIVE"
  );
}

export function canManageWorkflowLifecycle(role: string): boolean {
  return ["owner", "admin", "builder"].includes(role);
}

export function canDeleteWorkflow(
  role: string,
  ownerId: string,
  actorId: string,
): boolean {
  return (
    role === "owner" ||
    role === "admin" ||
    (role === "builder" && ownerId === actorId)
  );
}

export async function deleteWorkflow(
  workflow: WorkflowState,
  csrf: string,
): Promise<void> {
  await mutate<void>(
    `/api/v1/workflows/${encodeURIComponent(workflow.id)}`,
    csrf,
    undefined,
    { method: "DELETE", token: workflow.deletion_etag },
  );
}

export function workflowPermissions(role: string, workflow: unknown) {
  const active = workflowMutable(workflow);
  return {
    canEdit: active && canManageWorkflowLifecycle(role),
    canRun: active && ["owner", "admin", "builder", "operator"].includes(role),
  };
}

export function workflowOwnerLabel(ownerId: string, actorId: string): string {
  return ownerId === actorId ? "You" : "Workspace member";
}

export function workflowLifecycleChanged(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    ["WORKFLOW_ARCHIVED", "WORKFLOW_LIFECYCLE_CONFLICT"].includes(error.code)
  );
}

export function workflowLifecycleIdentity(
  previous: CommandIdentity | null,
  actorId: string,
  workflowId: string,
  action: "archive" | "unarchive",
  token: string,
): CommandIdentity {
  return commandIdentity(
    previous,
    JSON.stringify([actorId, workflowId, action, token]),
  );
}

export async function transitionWorkflow(
  workflowId: string,
  action: "archive" | "unarchive",
  csrf: string,
  token: string,
  key: string,
): Promise<LifecycleView> {
  return (
    await mutate<LifecycleView>(
      `/api/v1/workflows/${encodeURIComponent(workflowId)}/${action}`,
      csrf,
      undefined,
      { token, key },
    )
  ).value;
}

export function libraryEmptyTitle(
  state: WorkflowFilter,
  search: string,
): string {
  if (search.trim()) return "No matching loaded workflows";
  const titles: Record<WorkflowFilter, string> = {
    active: "No active workflows",
    draft: "No draft workflows",
    unpublished: "No draft workflows",
    published: "No published workflows",
    archived: "No archived workflows",
    all: "Your first workflow starts here",
  };
  return titles[state];
}
