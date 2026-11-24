import { useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { useWorkspace } from "./App";
import type { useAiSettings } from "./AiSettings";
import {
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
  type Versioned,
} from "./api";
import {
  planningActive,
  planningCanApply,
  type PlanningCreateRequest,
  type PlanningJob,
} from "./planning";
import { branchNode, controlNode } from "./graph";
import { ErrorNotice } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function BranchingGeneration({
  workflowId,
  draftToken,
  disabled,
  ai,
  onApply,
}: {
  workflowId: string;
  draftToken: string;
  disabled: boolean;
  ai: ReturnType<typeof useAiSettings>;
  onApply: (job: Versioned<PlanningJob>) => Promise<unknown>;
}) {
  const { session, workspace } = useWorkspace();
  const capture = useCommandScope(workspace.id);
  const [prompt, setPrompt] = useState("");
  const storageKey = `conceptflow.branching.${session.user_id}.${workflowId}`;
  const [jobId, setJobId] = useState(() => {
    try {
      return window.sessionStorage.getItem(storageKey) ?? "";
    } catch {
      return "";
    }
  });
  const [applied, setApplied] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const job = useQuery({
    queryKey: ["branching-generation", jobId],
    enabled: !!jobId,
    queryFn: () => request<PlanningJob>(`/api/v1/planning/jobs/${jobId}`),
    refetchInterval: (query) =>
      query.state.data && planningActive(query.state.data.value.state)
        ? 500
        : false,
  });
  const current = job.data?.value;
  const active =
    !!jobId && (job.isPending || (!!current && planningActive(current.state)));
  const generate = useMutation({
    mutationFn: async () => {
      if (
        disabled ||
        !workflowId ||
        !draftToken ||
        ai.blocker ||
        !ai.provider ||
        !ai.model
      )
        throw new Error("Save the draft and configure an AI provider first.");
      const isCurrent = capture();
      const body: PlanningCreateRequest = {
        purpose: "branching_workflow",
        workflow_id: workflowId,
        draft_edit_token: draftToken,
        prompt: prompt.trim(),
        provider: ai.provider.id,
        model: ai.model.id,
        allow_external_processing: ai.allowExternal,
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify(body),
      );
      const { value } = await mutate<PlanningJob>(
        `/api/v1/workspaces/${workspace.id}/planning/jobs`,
        session.csrf_token,
        body,
        { key: identity.current.key },
      );
      return { value, isCurrent };
    },
    onSuccess: ({ value, isCurrent }) => {
      if (!isCurrent()) return;
      identity.current = null;
      try {
        window.sessionStorage.setItem(storageKey, value.id);
      } catch {
        // Keep polling in memory if storage is unavailable.
      }
      setJobId(value.id);
    },
  });
  const cancel = useMutation({
    mutationFn: async () => {
      if (!job.data || !current || !planningActive(current.state)) return;
      await mutate(
        `/api/v1/planning/jobs/${current.id}/cancel`,
        session.csrf_token,
        undefined,
        { token: job.data.etag ?? `"${current.state_version}"` },
      );
      await job.refetch();
    },
  });
  const proposal = current?.result?.proposal;
  const applicable =
    !!current &&
    planningCanApply(current) &&
    proposal?.draft_edit_token === draftToken &&
    current.id !== applied;
  const apply = useMutation({
    mutationFn: async () => {
      if (disabled || !job.data || !applicable)
        throw new Error("Generate a proposal for the current saved draft.");
      await onApply(job.data);
      return job.data.value.id;
    },
    onSuccess: setApplied,
  });
  const busy = active || generate.isPending || apply.isPending;
  const definition = proposal?.definition as WorkflowDefinition | undefined;
  const labels = new Map(
    definition?.nodes.map((node) => [node.id, node.label]),
  );
  return (
    <details className="node-config-form">
      <summary>Generate branching workflow</summary>
      <form
        className="node-config-form"
        onSubmit={(event) => {
          event.preventDefault();
          generate.mutate();
        }}
      >
        <label>
          Branching instructions
          <textarea
            required
            maxLength={6000}
            rows={4}
            value={prompt}
            disabled={!draftToken || busy}
            onChange={(event) => setPrompt(event.target.value)}
          />
        </label>
        <p className="field-help">
          Describe the input to check, the routing rules, and what each route
          should do. The selected provider receives your instructions and the
          saved draft’s step names, routes, and schemas.
        </p>
        {(!draftToken || disabled) && (
          <p className="field-help">
            Save the draft and finish any open step edits to generate a
            proposal.
          </p>
        )}
        <div className="button-row">
          <button
            className="button button-small"
            disabled={
              disabled || !draftToken || busy || !!ai.blocker || !prompt.trim()
            }
          >
            Generate proposal
          </button>
          {active && current && (
            <button
              type="button"
              className="button button-small button-secondary"
              disabled={cancel.isPending}
              onClick={() => cancel.mutate()}
            >
              Cancel generation
            </button>
          )}
        </div>
      </form>
      {busy && (
        <p role="status">
          {apply.isPending
            ? "Applying proposal…"
            : "Generating a branching proposal…"}
        </p>
      )}
      <ErrorNotice
        error={generate.error || job.error || apply.error || cancel.error}
      />
      {current?.error_code && (
        <p role="alert">
          Generation ended with {current.error_code}. Review the instructions
          and retry.
        </p>
      )}
      {current?.result && (
        <div>
          <p>{current.result.summary}</p>
          {[...current.result.blockers, ...current.result.assumptions].map(
            (item, index) => (
              <p key={index}>{item}</p>
            ),
          )}
        </div>
      )}
      {definition &&
        current?.id !== applied &&
        !current?.applied_workflow_id && (
          <div>
            <h3>Proposed steps and routes</h3>
            <ul>
              {definition.nodes.map((node) => (
                <li key={node.id}>
                  <strong>{node.label}</strong>
                  {definition.edges
                    .filter((edge) => edge.from === node.id)
                    .map((edge) => (
                      <div key={edge.port}>
                        {edge.port} → {labels.get(edge.to)}
                      </div>
                    ))}
                  {controlNode(node.type) && (
                    <details>
                      <summary>
                        {branchNode(node.type)
                          ? "Routing rule"
                          : "Merge settings"}
                      </summary>
                      <pre>{JSON.stringify(node.config, null, 2)}</pre>
                    </details>
                  )}
                </li>
              ))}
            </ul>
            <p className="field-help">
              Generate and review code for any new Action before publishing.
            </p>
            {!applicable && (
              <p className="field-help">
                Generate again to review a proposal for the current draft.
              </p>
            )}
            <button
              type="button"
              className="button button-small"
              disabled={disabled || busy || !applicable}
              onClick={() => apply.mutate()}
            >
              Apply to draft
            </button>
          </div>
        )}
      {current && (current.id === applied || current.applied_workflow_id) && (
        <p role="status">Branching proposal saved to the draft.</p>
      )}
    </details>
  );
}
