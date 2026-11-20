import { useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { activeRun, request } from "./api";
import { canManageConnections } from "./connections";
import { connectorsEnabled, type ConnectorEffect } from "./connectors";
import { ConnectorEffectReview } from "./ConnectorViews";
import { ErrorNotice, Loading } from "./ui";

export function connectorEffectsPolling(runState: string): number | false {
  return activeRun(runState) ? 1500 : false;
}
export function RunConnectorEffects({
  runId,
  workspaceId,
  runState,
}: {
  runId: string;
  workspaceId: string;
  runState: string;
}) {
  const { workspace, session, capabilities } = useWorkspace();
  const allowed =
    canManageConnections(workspace.role) && workspace.id === workspaceId;
  const effects = useQuery({
    queryKey: ["connector-effects", workspaceId, session.user_id, runId],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<{ effects: ConnectorEffect[] }>(
          `/api/v1/workspaces/${workspaceId}/connector-effects?run_id=${encodeURIComponent(runId)}`,
        )
      ).value.effects,
    refetchInterval: connectorEffectsPolling(runState),
  });
  if (!allowed)
    return (
      <p className="notice">
        The run owner with a builder role reviews external actions in the run's
        workspace.
      </p>
    );
  return (
    <section className="panel" aria-label="External action approvals">
      <h2>External actions</h2>
      <p>
        Read operations use the active account grant. Each external change waits
        here for approval of its exact arguments. Declining stops that action.
      </p>
      {effects.isPending && <Loading label="Checking external actions…" />}
      <ErrorNotice
        error={effects.error}
        onRetry={() => void effects.refetch()}
      />
      {effects.data?.length === 0 && (
        <p className="muted">
          No external actions have been prepared for this run.
        </p>
      )}
      {effects.data?.map((effect) => (
        <ConnectorEffectReview
          key={effect.id}
          effect={effect}
          approvalDisabled={
            !connectorsEnabled(capabilities) || !activeRun(runState)
          }
        />
      ))}
    </section>
  );
}
