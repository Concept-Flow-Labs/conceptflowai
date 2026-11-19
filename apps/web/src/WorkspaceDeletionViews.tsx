import { Link } from "react-router-dom";
import {
  deletionCount,
  deletionCountLabel,
  type WorkspaceDeletion,
  type WorkspaceDeletionPlan,
} from "./workspaceDeletion";
import { Status } from "./ui";
import { usageUtc } from "./usage";
export function WorkspaceDeletionBanner({
  workspaceId,
  owner,
}: {
  workspaceId: string;
  owner: boolean;
}) {
  return (
    <div className="notice notice-warning" role="alert">
      <div>
        <strong>This workspace is being deleted</strong>
        <p>
          Future work is fenced. A deletion request is awaiting its recorded
          completion process; this banner does not confirm physical erasure.
        </p>
        {owner ? (
          <Link
            className="text-link"
            to={`/app/workspaces/${workspaceId}/deletion`}
          >
            Open retained deletion status
          </Link>
        ) : (
          <p>Contact the workspace owner for its retained deletion status.</p>
        )}
      </div>
    </div>
  );
}
export function DeletionConsequences() {
  return (
    <div className="notice notice-warning" role="alert">
      <div>
        <strong>Review the irreversible workspace fence</strong>
        <p>
          Requesting deletion immediately blocks future workspace work. This
          application provides no undo, cancellation or resume control for the
          fence.
        </p>
        <p>
          External actions already submitted may still complete. Existing signed
          upload/download URLs can remain usable until their expiry bounds.
          Fencing cannot recall a provider-accepted message.
        </p>
        <p>
          The current implementation records FENCED / AWAITING_OPERATOR. It does
          not physically erase files, workspace content or backups. An operator
          must complete the documented process.
        </p>
      </div>
    </div>
  );
}
export function DeletionCountTable({
  title,
  counts,
}: {
  title: string;
  counts: Record<string, number>;
}) {
  const entries = Object.entries(counts).sort(([left], [right]) =>
    left.localeCompare(right),
  );
  return (
    <section className="panel">
      <h2>{title}</h2>
      {entries.length ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Category</th>
                <th>Observed count</th>
              </tr>
            </thead>
            <tbody>
              {entries.map(([label, value]) => (
                <tr key={label}>
                  <th scope="row">{deletionCountLabel(label)}</th>
                  <td>{deletionCount(value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">No categories were reported in this plan.</p>
      )}
    </section>
  );
}
export function DeletionPlanSummary({ plan }: { plan: WorkspaceDeletionPlan }) {
  return (
    <>
      <section className="panel">
        <div className="section-heading">
          <h2>Reviewed workspace scope</h2>
          <Status state={plan.lifecycle_state} />
        </div>
        <dl className="detail-list">
          <div>
            <dt>Target workspace name</dt>
            <dd>{plan.workspace_name || "Name unavailable"}</dd>
          </div>
          <div>
            <dt>Target workspace reference</dt>
            <dd className="delivery-break">{plan.workspace_id}</dd>
          </div>
          <div>
            <dt>Plan observed</dt>
            <dd>{usageUtc(plan.observed_at)}</dd>
          </div>
          <div>
            <dt>Lifecycle version</dt>
            <dd>{plan.lifecycle_version}</dd>
          </div>
          <div>
            <dt>Policy version</dt>
            <dd>{plan.policy_version}</dd>
          </div>
          <div>
            <dt>Retained artifact pins</dt>
            <dd>{deletionCount(plan.artifact_pin_count)}</dd>
          </div>
          <div>
            <dt>Uncertain external effects</dt>
            <dd>{deletionCount(plan.uncertain_effects)}</dd>
          </div>
        </dl>
        {plan.uncertain_effects > 0 && (
          <p className="danger-text">
            Some external outcomes are uncertain. Actions may already have
            occurred; this request does not cancel or reverse them.
          </p>
        )}
      </section>
      <DeletionCountTable
        title="Records observed in this plan"
        counts={plan.record_counts}
      />
      <DeletionCountTable
        title="Active work observed in this plan"
        counts={plan.active_work}
      />
      <section className="panel">
        <h2>Outstanding capability and worker bounds</h2>
        <dl className="detail-list">
          <div>
            <dt>Latest outstanding upload expiry</dt>
            <dd>
              {plan.max_upload_capability_expires_at
                ? usageUtc(plan.max_upload_capability_expires_at)
                : "No upload expiry reported"}
            </dd>
          </div>
          <div>
            <dt>Latest outstanding worker deadline</dt>
            <dd>
              {plan.max_worker_deadline_at
                ? usageUtc(plan.max_worker_deadline_at)
                : "No worker deadline reported"}
            </dd>
          </div>
          <div>
            <dt>Maximum issued download capability lifetime</dt>
            <dd>{plan.download_capability_max_seconds} seconds</dd>
          </div>
          <div>
            <dt>Observed maximum capability expiry</dt>
            <dd>{usageUtc(plan.outstanding_max_capability_expiry)}</dd>
          </div>
        </dl>
        <p className="field-help">
          These bounds do not revoke already issued signed URLs. The accepted
          request records its own earliest operator-cleanup bound, not a
          promised completion time.
        </p>
      </section>
      <BackupRetentionNotice notice={plan.backup_retention_notice} />
      <details className="panel">
        <summary>Inspect the exact reviewed plan hash</summary>
        <p className="delivery-break">{plan.plan_hash}</p>
      </details>
    </>
  );
}
export function BackupRetentionNotice({ notice }: { notice: string }) {
  return (
    <section className="panel">
      <h2>Backup and retained-copy notice</h2>
      <p>
        {notice ||
          "No backup retention period was supplied. Ask the operator for the applicable retention process."}
      </p>
      <p className="field-help">
        Submitting this request does not prove deletion of backups, retained
        copies or externally received messages.
      </p>
    </section>
  );
}
export function DeletionStatusSummary({
  status,
}: {
  status: WorkspaceDeletion;
}) {
  return (
    <>
      <section className="panel" aria-live="polite">
        <div className="section-heading">
          <h2>Recorded deletion request</h2>
          <Status state={status.state} />
        </div>
        <dl className="detail-list">
          <div>
            <dt>Target workspace reference</dt>
            <dd className="delivery-break">{status.workspace_id}</dd>
          </div>
          <div>
            <dt>Current phase</dt>
            <dd>{status.phase.toLowerCase().replaceAll("_", " ")}</dd>
          </div>
          <div>
            <dt>Requested</dt>
            <dd>{usageUtc(status.requested_at)}</dd>
          </div>
          <div>
            <dt>Earliest operator cleanup time</dt>
            <dd>{usageUtc(status.not_before)}</dd>
          </div>
        </dl>
        <p>
          The earliest cleanup time is a safety lower bound, not a completion
          deadline.
        </p>
        {status.state === "FENCED" && (
          <p>
            Future workspace work is fenced. The request is awaiting operator
            completion.
          </p>
        )}
        <p>
          This page reports the recorded request state. It does not certify
          physical erasure of files, workspace content or backups. There is no
          cancellation or workspace-resume control here.
        </p>
        <details>
          <summary>Request integrity references</summary>
          <dl className="detail-list">
            <div>
              <dt>Request reference</dt>
              <dd className="delivery-break">{status.id}</dd>
            </div>
            <div>
              <dt>Generation</dt>
              <dd className="delivery-break">{status.generation}</dd>
            </div>
            <div>
              <dt>Reviewed plan hash</dt>
              <dd className="delivery-break">{status.plan_hash}</dd>
            </div>
            <div>
              <dt>Policy version</dt>
              <dd>{status.policy_version}</dd>
            </div>
          </dl>
        </details>
      </section>
      <BackupRetentionNotice notice={status.backup_retention_notice} />
    </>
  );
}
