import { request } from "./api";
import type { components } from "./generated/api";

export type ActionTestSource = {
  runId: string;
  stepId: string;
  nodeId: string;
};

export function actionTestPath(workflowId: string, source: ActionTestSource) {
  const query = new URLSearchParams(source);
  return `/app/workflows/${encodeURIComponent(workflowId)}/build?${query}`;
}

export function actionTestSource(query: URLSearchParams) {
  const runId = query.get("runId");
  const stepId = query.get("stepId");
  const nodeId = query.get("nodeId");
  return runId && stepId && nodeId ? { runId, stepId, nodeId } : undefined;
}

export function actionInputQuery(
  userId: string,
  workflowId: string,
  source: ActionTestSource,
) {
  const { runId, stepId, nodeId } = source;
  return {
    queryKey: ["action-run-input", userId, workflowId, runId, stepId, nodeId],
    gcTime: 0,
    retry: false,
    queryFn: async () => {
      const { value } = await request<components["schemas"]["ActionInputView"]>(
        `/api/v1/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(stepId)}/action-input`,
      );
      if (value.workflow_id !== workflowId || value.node_id !== nodeId)
        throw new Error("This run input belongs to a different Action.");
      return value.input_json;
    },
  };
}
