import { useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { ApiError, request } from "./api";
import { Empty, ErrorNotice, Loading, PageHeading } from "./ui";
import {
  canViewUsage,
  usageAmount,
  usageUtc,
  type UsageMetric,
  type UsageView,
} from "./usage";

export function UsagePage() {
  const { workspace } = useWorkspace();
  const allowed = canViewUsage(workspace.role);
  const usage = useQuery({
    queryKey: ["usage", workspace.id],
    enabled: allowed,
    queryFn: async () =>
      (await request<UsageView>(`/api/v1/workspaces/${workspace.id}/usage`))
        .value,
  });
  if (
    !allowed ||
    (usage.error instanceof ApiError && usage.error.status === 403)
  )
    return <UsageAccessNotice />;
  if (usage.isPending)
    return <Loading label="Loading workspace usage and allowances…" />;
  if (usage.error || !usage.data)
    return (
      <ErrorNotice error={usage.error} onRetry={() => void usage.refetch()} />
    );
  return (
    <>
      <PageHeading
        eyebrow="WORKSPACE USAGE"
        title="Usage and allowances"
        action={
          <button
            className="button button-secondary"
            type="button"
            disabled={usage.isFetching}
            onClick={() => void usage.refetch()}
          >
            {usage.isFetching ? "Refreshing…" : "Refresh usage"}
          </button>
        }
      >
        View enforced allowances, current reservations and accounted usage.
        Values reflect the server's latest snapshot.
      </PageHeading>
      <UsageSummary usage={usage.data} />
    </>
  );
}
export function UsageAccessNotice() {
  return (
    <Empty title="Usage access is restricted">
      A workspace owner, admin or builder can review usage and allowances.
      Select a workspace where your account has one of these roles.
    </Empty>
  );
}
export function UsageSummary({ usage }: { usage: UsageView }) {
  return (
    <>
      {usage.blocked && (
        <div className="notice notice-warning" role="alert">
          <div>
            <strong>Usage accounting needs review</strong>
            <p>
              This workspace has a blocked budget. Ask the operator to review
              its accounting before starting further budgeted work.
            </p>
          </div>
        </div>
      )}
      <section className="panel">
        <h2>Reporting window</h2>
        <dl className="detail-list">
          <div>
            <dt>Period starts</dt>
            <dd>{usageUtc(usage.period_start)}</dd>
          </div>
          <div>
            <dt>Daily window resets</dt>
            <dd>{usageUtc(usage.period_end)}</dd>
          </div>
          <div>
            <dt>Snapshot generated</dt>
            <dd>{usageUtc(usage.generated_at)}</dd>
          </div>
        </dl>
        <p className="field-help">
          Daily allowances use the UTC day. Active-run concurrency is a current
          count. Active-import concurrency includes scanning and finalization;
          private storage is an observed account total. Their notes explain how
          each metric is measured.
        </p>
      </section>
      {usage.metrics.length ? (
        <div className="usage-grid">
          {usage.metrics.map((metric) => (
            <UsageMetricCard key={metric.id} metric={metric} />
          ))}
        </div>
      ) : (
        <Empty title="No usage metrics are available">
          The server returned no usage measurements for this workspace. Refresh
          after the relevant services are configured.
        </Empty>
      )}
      <section className="panel">
        <h2>Per-operation limits</h2>
        <dl className="detail-list">
          <div>
            <dt>Maximum upload size</dt>
            <dd>{usageAmount(usage.limits.upload_max_bytes, "bytes")}</dd>
          </div>
          <div>
            <dt>Maximum source data rows</dt>
            <dd>{usage.limits.table_max_rows.toLocaleString("en-US")}</dd>
          </div>
          <div>
            <dt>Artifact budget per run</dt>
            <dd>{usageAmount(usage.limits.run_artifact_max_bytes, "bytes")}</dd>
          </div>
          <div>
            <dt>Active run execution timeout</dt>
            <dd>
              {usage.limits.run_active_timeout_seconds.toLocaleString("en-US")}{" "}
              seconds
            </dd>
          </div>
        </dl>
        <p className="field-help">
          Source and generated artifacts share the per-run artifact budget.
          These are configured processing bounds. They do not establish a paid
          plan, price or aggregate storage quota.
        </p>
      </section>
    </>
  );
}
export function UsageMetricCard({ metric }: { metric: UsageMetric }) {
  const concurrency = ["active_runs", "active_imports"].includes(metric.id);
  const status = !metric.enabled
    ? "Disabled"
    : metric.enforced
      ? "Enforced allowance"
      : "Observed usage";
  return (
    <section className="panel" aria-labelledby={`usage-metric-${metric.id}`}>
      <div className="section-heading">
        <div>
          <p className="eyebrow">
            {metric.scope === "workspace"
              ? "WORKSPACE"
              : "YOUR ACCOUNT IN THIS WORKSPACE"}
          </p>
          <h2 id={`usage-metric-${metric.id}`}>{metric.label}</h2>
        </div>
        <span className="status status-neutral">{status}</span>
      </div>
      <dl className="detail-list">
        <div>
          <dt>{concurrency ? "Current reserved concurrency" : "Reserved"}</dt>
          <dd>{usageAmount(metric.reserved, metric.unit, metric.known)}</dd>
        </div>
        <div>
          <dt>{concurrency ? "Current accounted concurrency" : "Accounted"}</dt>
          <dd>{usageAmount(metric.settled, metric.unit, metric.known)}</dd>
        </div>
        <div>
          <dt>Configured allowance</dt>
          <dd>
            {metric.limit === null
              ? metric.enforced
                ? "No configured limit"
                : "No enforced quota"
              : usageAmount(metric.limit, metric.unit)}
          </dd>
        </div>
        <div>
          <dt>Remaining allowance</dt>
          <dd>
            {metric.remaining === null
              ? "Not applicable"
              : usageAmount(metric.remaining, metric.unit, metric.known)}
          </dd>
        </div>
      </dl>
      <p className="field-help">{metric.note}</p>
      {!metric.known && (
        <p className="field-help">
          {metric.unit === "microusd"
            ? "Monetary accounting is not fully priced. Unknown cost is not zero and is not an invoice."
            : "This usage measurement is incomplete. Unknown usage is not zero."}
        </p>
      )}
      {!metric.enabled && (
        <p className="field-help">
          This feature is disabled or unavailable. Retained measurements
          describe its recorded accounting.
        </p>
      )}
    </section>
  );
}
