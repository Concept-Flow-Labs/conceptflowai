import { useRef } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { commandIdentity, mutate, type CommandIdentity, type Run } from "./api";
import { useWorkspace } from "./App";
import { ErrorNotice } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function RunRecovery({ run, token }: { run: Run; token: string }) {
  const { session } = useWorkspace();
  const navigate = useNavigate();
  const client = useQueryClient();
  const capture = useCommandScope(run.workspace_id);
  const identity = useRef<CommandIdentity | null>(null);
  const resume = useMutation({
    mutationFn: async () => {
      const isCurrent = capture();
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([run.id, token]),
      );
      const result = await mutate<Run>(
        `/api/v1/runs/${encodeURIComponent(run.id)}/resume`,
        session.csrf_token,
        undefined,
        { key: identity.current.key, token },
      );
      return { result, isCurrent };
    },
    onSuccess: ({ result, isCurrent }) => {
      if (!isCurrent()) return;
      client.setQueryData(["run", result.value.id], result);
      void client.invalidateQueries({
        queryKey: ["function-runs", run.workflow_id],
      });
      navigate(`/app/runs/${result.value.id}`);
    },
  });
  return (
    <section className="panel" aria-label="Workflow recovery">
      <h2>Workflow recovery</h2>
      {run.error_code === "CONNECTOR_OUTCOME_UNKNOWN" ? (
        <p>
          Check the destination to resolve the uncertain connector write before
          starting new work.
        </p>
      ) : (
        <>
          <p>
            A linked continuation starts at the failed step with the original
            inputs and workflow version. Completed steps are reused. Any later
            connector write still requires approval.
          </p>
          <button
            className="button"
            type="button"
            disabled={resume.isPending}
            onClick={() => resume.mutate()}
          >
            {resume.isPending ? "Resuming…" : "Resume failed workflow"}
          </button>
          <ErrorNotice error={resume.error} />
        </>
      )}
    </section>
  );
}
