import { Link } from "react-router-dom";
import { failureMessage } from "./api";
import { CollectionScope } from "./SchedulingViews";
import type { InputCollection } from "./scheduling";
import {
  connectionPolicyMatches,
  type Connection,
  type ConnectionProvider,
  type ConnectionFile,
  type ConnectionImport,
} from "./connections";
import { Status, bytes, shortDate } from "./ui";
import { PollingScope } from "./ConnectionPollingViews";

export function ConnectionsUnavailable({ enabled }: { enabled: boolean }) {
  return (
    <div className="notice" role="status">
      <div>
        <strong>
          {enabled
            ? "No approved source account is configured for you."
            : "Connection imports are disabled."}
        </strong>
        <p>
          Ask the operator to configure an IMAP account and approved folder for
          your workspace and account. Existing grants and import history remain
          available; pause and revoke controls remain available.
        </p>
      </div>
    </div>
  );
}
export function ConnectionProviderScope({
  provider,
}: {
  provider: ConnectionProvider;
}) {
  return (
    <dl className="detail-grid">
      <div>
        <dt>Approved source</dt>
        <dd>{provider.label} · IMAP</dd>
      </div>
      <div>
        <dt>Account</dt>
        <dd>{provider.account_identity}</dd>
      </div>
      <div>
        <dt>Server</dt>
        <dd>{provider.server}</dd>
      </div>
      <div>
        <dt>Folder</dt>
        <dd>{provider.folder}</dd>
      </div>
      <div>
        <dt>Messages per import</dt>
        <dd>At most {provider.max_messages_per_import}</dd>
      </div>
      <div>
        <dt>Total attachment budget per import</dt>
        <dd>{bytes(provider.max_import_bytes)}</dd>
      </div>
      <div>
        <dt>Requests per UTC day</dt>
        <dd>{provider.daily_request_limit.toLocaleString("en-US")}</dd>
      </div>
      <div>
        <dt>Credential version</dt>
        <dd>{provider.credential_version}</dd>
      </div>
    </dl>
  );
}
export function ConnectionScope({
  connection,
  provider,
  collection,
}: {
  connection: Connection;
  provider: ConnectionProvider | undefined;
  collection: InputCollection | undefined;
}) {
  return (
    <>
      {connectionPolicyMatches(connection, provider) && provider ? (
        <ConnectionProviderScope provider={provider} />
      ) : (
        <p className="notice">
          The current operator policy is unavailable or differs from this grant.
          Stored source and policy references remain below. Review a new grant
          before further imports.
        </p>
      )}
      <dl className="detail-grid">
        <div>
          <dt>Grant state</dt>
          <dd>
            <Status state={connection.state} />
          </dd>
        </div>
        <div>
          <dt>Read start</dt>
          <dd>
            {connection.start_mode === "new_only"
              ? "New messages after the first import establishes its baseline"
              : "Existing messages included by explicit consent"}
          </dd>
        </div>
        <div>
          <dt>Grant expires</dt>
          <dd>{shortDate(connection.expires_at)}</dd>
        </div>
        <div>
          <dt>Authorized workspace role</dt>
          <dd>{connection.authorized_role}</dd>
        </div>
        <div>
          <dt>Messages per import</dt>
          <dd>{connection.max_messages_per_import}</dd>
        </div>
        <div>
          <dt>Import byte budget</dt>
          <dd>{bytes(connection.max_import_bytes)}</dd>
        </div>
        <div>
          <dt>Requests per UTC day</dt>
          <dd>{connection.daily_request_limit.toLocaleString("en-US")}</dd>
        </div>
        <div>
          <dt>Source identity</dt>
          <dd className="mono">{connection.source_identity}</dd>
        </div>
        <div>
          <dt>Operator policy</dt>
          <dd>
            {connection.policy_id}
            <br />
            <span className="mono">{connection.policy_hash}</span>
          </dd>
        </div>
        <div>
          <dt>Collection policy</dt>
          <dd>
            Version {connection.collection_policy_version}
            <br />
            <span className="mono">{connection.collection_policy_hash}</span>
          </dd>
        </div>
        <div>
          <dt>Credential / revocation version</dt>
          <dd>
            {connection.credential_version} / {connection.revocation_generation}
          </dd>
        </div>
        <div>
          <dt>Scope hash</dt>
          <dd className="mono">{connection.scope_hash}</dd>
        </div>
      </dl>
      <PollingScope connection={connection} />
      {collection ? (
        <CollectionScope collection={collection} />
      ) : (
        <p>Load the selected collection to review its policy.</p>
      )}
      <p className="field-help">
        This app grant permits bounded attachment reads from the selected
        source. Credentials stay with the operator. CSV/XLSX attachments are
        copied to private storage, scanned and, when compatible, enrolled in
        this collection. Already active schedules may consume newly enrolled
        files. This grants no sending action or AI processing.
      </p>
    </>
  );
}
export function ConnectionImportStatus({ job }: { job: ConnectionImport }) {
  const descriptions: Record<string, string> = {
    QUEUED: "Waiting for the source worker. No automatic retry is scheduled.",
    RUNNING:
      "Reading a bounded source page with the current grant. Mailbox messages are not marked read or changed by this adapter.",
    WAITING_SCAN:
      "Attachments are in private storage and waiting for validation. A downloaded file is not yet an enrolled input.",
    FINALIZING:
      "Checking the validated attachments against the pinned collection policy before enrollment.",
    SUCCEEDED:
      "The bounded import finished. Review each file's enrollment state; a successful job can contain rejected or no eligible files.",
    FAILED:
      "The import stopped. Review its error and files before explicitly starting a linked retry.",
    CANCELLED:
      "The import was cancelled. Previously stored files or enrolled inputs may remain.",
    NEEDS_ATTENTION:
      "The import needs review. Previously started reads are not silently replayed.",
  };
  return (
    <section className="panel">
      <h2>Import outcome</h2>
      <p role="status">
        <Status state={job.state} />{" "}
        {descriptions[job.state] ??
          "Refresh the current import status before acting."}
      </p>
      <dl className="detail-grid">
        <div>
          <dt>Import trigger</dt>
          <dd>
            {job.poll_occurrence_id
              ? "Reviewed interval poll"
              : job.retry_of_job_id
                ? "Explicit linked retry"
                : "Explicit manual import"}
          </dd>
        </div>
        <div>
          <dt>Files recorded</dt>
          <dd>{job.file_count}</dd>
        </div>
        <div>
          <dt>Bytes recorded</dt>
          <dd>{bytes(job.total_bytes)}</dd>
        </div>
        <div>
          <dt>Request allowance</dt>
          <dd>{job.request_allowance}</dd>
        </div>
        <div>
          <dt>Allowance accounting</dt>
          <dd>{job.reservation_state.toLowerCase()}</dd>
        </div>
        <div>
          <dt>Started</dt>
          <dd>{shortDate(job.created_at)}</dd>
        </div>
        <div>
          <dt>Expires</dt>
          <dd>{shortDate(job.expires_at)}</dd>
        </div>
      </dl>
      {job.error_code && (
        <p className="notice notice-error">
          {failureMessage(job.error_code)}{" "}
          <span className="error-code">{job.error_code}</span>
        </p>
      )}
      {job.retry_of_job_id && (
        <p>
          This is an explicit retry of{" "}
          <Link
            className="text-link"
            to={`/app/connection-imports/${job.retry_of_job_id}`}
          >
            the earlier import
          </Link>
          .
        </p>
      )}
    </section>
  );
}
export function ConnectionFileList({ files }: { files: ConnectionFile[] }) {
  return (
    <section className="panel">
      <h2>Private attachment receipts</h2>
      {files.length ? (
        files.map((file) => (
          <article className="revision" key={file.id}>
            <h3>{file.file_name}</h3>
            <p>
              <Status state={file.state} /> · {bytes(file.size_bytes)} ·{" "}
              {file.media_type === "text/csv" ? "CSV" : "XLSX"}
            </p>
            <p className="mono">SHA-256 {file.sha256}</p>
            <p>
              {file.state === "ENROLLED" && file.input_item_id ? (
                <>
                  <Link
                    className="text-link"
                    to={`/app/inputs/${file.collection_id}`}
                  >
                    View enrolled input in collection
                  </Link>{" "}
                  · Input {file.input_item_id}
                </>
              ) : file.state === "SCAN_PENDING" ? (
                "Validation and collection enrollment are still pending."
              ) : file.state === "REJECTED" ? (
                "This attachment was not enrolled."
              ) : (
                "The private upload has not completed."
              )}
            </p>
            {file.error_code && (
              <p>
                {failureMessage(file.error_code)}{" "}
                <span className="error-code">{file.error_code}</span>
              </p>
            )}
          </article>
        ))
      ) : (
        <p className="muted">
          No attachment receipt has been recorded. A baseline-only import or a
          page with no compatible attachments may have no files.
        </p>
      )}
      <p className="field-help">
        Showing up to 100 receipts. Enrollment, source import and report
        execution are separate states.
      </p>
    </section>
  );
}
