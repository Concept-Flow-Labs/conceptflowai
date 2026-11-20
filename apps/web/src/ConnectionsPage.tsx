import { useEffect, useRef, useState } from "react";
import {
  Link,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import {
  ApiError,
  commandIdentity,
  mutate,
  request,
  type CommandIdentity,
} from "./api";
import {
  canManageConnections,
  connectionCanActivate,
  connectionCanImport,
  connectionEtagValid,
  connectionImportActive,
  connectionRetryEligible,
  connectionReviewKey,
  changeConnectionState,
  startConnectionImport,
  cancelConnectionImport,
  historicalReadKey,
  cadencePayload,
  pollIntervalValid,
  connectionPollingInterval,
  type Connection,
  type ConnectionProvider,
  type ConnectionRequest,
  type ConnectionImport,
  type ConnectionFile,
  type ConnectionPoll,
} from "./connections";
import { PollingEditor, PollHistory } from "./ConnectionPollingViews";
import {
  ConnectionFileList,
  ConnectionImportStatus,
  ConnectionProviderScope,
  ConnectionScope,
  ConnectionsUnavailable,
} from "./ConnectionViews";
import { CollectionScope } from "./SchedulingViews";
import type { InputCollection } from "./scheduling";
import {
  Empty,
  ErrorNotice,
  Loading,
  PageHeading,
  Status,
  shortDate,
} from "./ui";
import { useCommandScope } from "./useCommandScope";

export function ConnectionsPage() {
  const { connectionId } = useParams();
  const { workspace } = useWorkspace();
  return connectionId ? (
    <ConnectionDetail key={connectionId} connectionId={connectionId} />
  ) : (
    <ConnectionsLibrary key={workspace.id} />
  );
}

function useConnectionData(connectionId: string) {
  const { workspace, setWorkspace, capabilities } = useWorkspace();
  const allowed = canManageConnections(workspace.role);
  const connection = useQuery({
    queryKey: ["connection", connectionId],
    enabled: !!connectionId && allowed,
    queryFn: () => request<Connection>(`/api/v1/connections/${connectionId}`),
    refetchInterval: (query) =>
      connectionPollingInterval(
        query.state.data?.value,
        !!capabilities.features.connections,
      ),
  });
  const record = connection.data?.value;
  const providers = useQuery({
    queryKey: ["connection-providers", record?.workspace_id],
    enabled: !!record && allowed,
    queryFn: async () =>
      (
        await request<ConnectionProvider[]>(
          `/api/v1/workspaces/${record!.workspace_id}/connections/providers`,
        )
      ).value,
  });
  const collection = useQuery({
    queryKey: ["input-collection", record?.collection_id],
    enabled: !!record && allowed,
    queryFn: () =>
      request<InputCollection>(
        `/api/v1/input-collections/${record!.collection_id}`,
      ),
  });
  const jobs = useQuery({
    queryKey: ["connection-imports", connectionId],
    enabled: !!record && allowed,
    queryFn: async () =>
      (
        await request<ConnectionImport[]>(
          `/api/v1/connections/${connectionId}/imports?limit=100`,
        )
      ).value,
    refetchInterval: (query) =>
      query.state.data?.some((job) => connectionImportActive(job.state))
        ? 1500
        : connectionPollingInterval(
            record,
            !!capabilities.features.connections,
          ),
  });
  useEffect(() => {
    if (record && record.workspace_id !== workspace.id)
      setWorkspace(record.workspace_id);
  }, [record, workspace.id, setWorkspace]);
  const jobsVersion = jobs.data
    ?.map((job) => `${job.id}:${job.state_version}`)
    .join(",");
  const refreshConnection = connection.refetch;
  useEffect(() => {
    if (jobsVersion !== undefined) void refreshConnection();
  }, [jobsVersion, refreshConnection]);
  return {
    connection,
    providers,
    collection,
    jobs,
    provider: providers.data?.find((value) => value.id === record?.policy_id),
  };
}

function ConnectionsLibrary() {
  const { workspace, session, capabilities } = useWorkspace();
  const [search] = useSearchParams();
  const replaces = search.get("replaces");
  const client = useQueryClient();
  const navigate = useNavigate();
  const capture = useCommandScope(workspace.id);
  const identity = useRef<CommandIdentity | null>(null);
  const [name, setName] = useState("");
  const [policyId, setPolicyId] = useState("");
  const [collectionId, setCollectionId] = useState("");
  const [days, setDays] = useState(7);
  const [startMode, setStartMode] = useState<"new_only" | "existing">(
    "new_only",
  );
  const [historyConsent, setHistoryConsent] = useState("");
  const [polling, setPolling] = useState(false);
  const [intervalMinutes, setIntervalMinutes] = useState(120);
  const pollEveryMinutes = polling ? intervalMinutes : null;
  const allowed = canManageConnections(workspace.role);
  const enabled = !!capabilities.features.connections;
  const providers = useQuery({
    queryKey: ["connection-providers", workspace.id],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<ConnectionProvider[]>(
          `/api/v1/workspaces/${workspace.id}/connections/providers`,
        )
      ).value,
  });
  const collections = useQuery({
    queryKey: ["input-collections", workspace.id],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<InputCollection[]>(
          `/api/v1/workspaces/${workspace.id}/input-collections?limit=100`,
        )
      ).value,
  });
  const connections = useQuery({
    queryKey: ["connections", workspace.id],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<Connection[]>(
          `/api/v1/workspaces/${workspace.id}/connections?limit=100`,
        )
      ).value,
  });
  const previous = useQuery({
    queryKey: ["connection", replaces],
    enabled: !!replaces && allowed,
    queryFn: () => request<Connection>(`/api/v1/connections/${replaces}`),
  });
  const provider = providers.data?.find((value) => value.id === policyId);
  const collection = collections.data?.find(
    (value) =>
      value.id === collectionId &&
      value.state === "ACTIVE" &&
      value.owner_user_id === session.user_id,
  );
  const historyScope = historicalReadKey(
    workspace.id,
    provider,
    collection,
    days,
    startMode,
    replaces,
    pollEveryMinutes,
  );
  const validReplacement =
    !replaces ||
    (!!previous.data &&
      previous.data.value.workspace_id === workspace.id &&
      ["PAUSED", "REVOKED", "NEEDS_AUTH"].includes(previous.data.value.state));
  const valid =
    enabled &&
    allowed &&
    !!provider &&
    !!collection &&
    !!name.trim() &&
    name.trim().length <= 100 &&
    Number.isSafeInteger(days) &&
    days >= 1 &&
    days <= provider.grant_max_days &&
    validReplacement &&
    pollIntervalValid(provider, pollEveryMinutes) &&
    (startMode === "new_only" || historyConsent === historyScope);
  const create = useMutation({
    mutationFn: async () => {
      if (!valid || !provider || !collection)
        throw new Error(
          "Review the current source, collection, expiry and historical-read consent.",
        );
      const payload: ConnectionRequest = {
        name: name.trim(),
        policy_id: provider.id,
        collection_id: collection.id,
        collection_policy_version: collection.policy_version,
        collection_policy_hash: collection.policy_hash,
        start_mode: startMode,
        grant_days: days,
        replaces_connection_id: replaces,
        ...cadencePayload(pollEveryMinutes),
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspace.id, payload]),
      );
      const current = capture();
      const result = await mutate<Connection>(
        `/api/v1/workspaces/${workspace.id}/connections`,
        session.csrf_token,
        payload,
        { key: identity.current.key },
      );
      return { result, current };
    },
    onSuccess: ({ result, current }) => {
      client.setQueryData(["connection", result.value.id], result);
      void client.invalidateQueries({
        queryKey: ["connections", workspace.id],
      });
      if (current()) navigate(`/app/connections/${result.value.id}`);
    },
  });
  if (!allowed) return <ConnectionsRestricted />;
  return (
    <>
      <PageHeading
        eyebrow="PRIVATE SOURCE ACCOUNTS"
        title="Mailbox connections"
      >
        Review an operator-approved IMAP source and its destination collection.
        Creating a grant does not activate it or read mail.
      </PageHeading>
      {(!enabled || providers.data?.length === 0) && (
        <ConnectionsUnavailable enabled={enabled} />
      )}
      <ErrorNotice
        error={providers.error}
        onRetry={() => void providers.refetch()}
      />
      <ErrorNotice
        error={connections.error}
        onRetry={() => void connections.refetch()}
      />
      <section className="panel recent-runs">
        <h2>Your source grants</h2>
        {connections.isPending ? (
          <Loading label="Loading source grants…" />
        ) : connections.data?.length ? (
          connections.data.map((connection) => (
            <Link key={connection.id} to={`/app/connections/${connection.id}`}>
              <Status state={connection.state} />
              <span>{connection.name}</span>
              <span>
                IMAP ·{" "}
                {connection.poll_every_minutes == null
                  ? "manual"
                  : `every ${connection.poll_every_minutes} min`}{" "}
                · expires {shortDate(connection.expires_at)}
              </span>
              <span className="text-link">Review grant</span>
            </Link>
          ))
        ) : (
          <p className="muted">No source grant has been created.</p>
        )}
        <p className="field-help">
          Showing up to 100 grants. Credentials are never entered or displayed
          here.
        </p>
      </section>
      <form
        className="panel planning-form"
        aria-label="Create source grant"
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <h2>
          {replaces ? "Prepare a reconnect grant" : "Prepare a source grant"}
        </h2>
        {replaces && (
          <>
            <ErrorNotice error={previous.error} />
            <p>
              A reconnect creates a new grant with a separate review and expiry.
              It does not restore a revoked grant or transfer an old cursor.
            </p>
            {previous.data && (
              <p>
                Replacing{" "}
                <Link className="text-link" to={`/app/connections/${replaces}`}>
                  {previous.data.value.name}
                </Link>
                .{" "}
                {validReplacement
                  ? "Select the current approved account and collection again."
                  : "Pause or revoke the existing grant first."}
              </p>
            )}
          </>
        )}
        <fieldset
          disabled={!enabled || create.isPending || !providers.data?.length}
        >
          <legend className="sr-only">Source and collection scope</legend>
          <label htmlFor="connection-name">Grant name</label>
          <input
            id="connection-name"
            maxLength={100}
            required
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
          <label htmlFor="connection-provider">Approved IMAP source</label>
          <select
            id="connection-provider"
            required
            value={policyId}
            onChange={(event) => setPolicyId(event.target.value)}
          >
            <option value="">Choose an account and folder</option>
            {providers.data?.map((value) => (
              <option key={value.id} value={value.id}>
                {value.label} · {value.account_identity} · {value.folder}
              </option>
            ))}
          </select>
          {provider && <ConnectionProviderScope provider={provider} />}
          <label htmlFor="connection-collection">
            Destination input collection
          </label>
          <select
            id="connection-collection"
            required
            value={collectionId}
            onChange={(event) => setCollectionId(event.target.value)}
          >
            <option value="">Choose an active collection you own</option>
            {collections.data
              ?.filter(
                (value) =>
                  value.state === "ACTIVE" &&
                  value.owner_user_id === session.user_id,
              )
              .map((value) => (
                <option value={value.id} key={value.id}>
                  {value.name} · {value.source_format.toUpperCase()} · policy{" "}
                  {value.policy_version}
                </option>
              ))}
          </select>
          {collection && <CollectionScope collection={collection} />}
          <p className="field-help">
            <Link className="text-link" to="/app/inputs">
              Manage collections
            </Link>
            . Imported files must match the selected immutable CSV/XLSX policy
            before enrollment. Existing schedules may consume new enrolled
            inputs.
          </p>
          <label htmlFor="connection-start">Which messages may be read?</label>
          <select
            id="connection-start"
            value={startMode}
            onChange={(event) => {
              setStartMode(event.target.value as "new_only" | "existing");
              setHistoryConsent("");
            }}
          >
            <option value="new_only">
              New messages only (start with a baseline)
            </option>
            <option value="existing">
              Include existing messages (explicit consent)
            </option>
          </select>
          <p className="field-help">
            With new messages only, the first import establishes the mailbox
            baseline and skips messages already present at that time. Later
            imports can read newer messages.
          </p>
          <PollingEditor
            provider={provider}
            minutes={pollEveryMinutes}
            intervalDraft={intervalMinutes}
            disabled={!enabled || create.isPending}
            onModeChange={(scheduled) => {
              setPolling(scheduled);
              if (scheduled)
                setIntervalMinutes(
                  Math.max(120, provider?.minimum_poll_minutes ?? 120),
                );
              setHistoryConsent("");
            }}
            onIntervalChange={setIntervalMinutes}
          />
          <label htmlFor="connection-days">Grant lifetime (days)</label>
          <input
            id="connection-days"
            type="number"
            min={1}
            max={provider?.grant_max_days ?? 90}
            required
            value={days || ""}
            onChange={(event) => setDays(event.target.valueAsNumber || 0)}
          />
          {startMode === "existing" && (
            <label className="consent">
              <input
                type="checkbox"
                checked={historyConsent === historyScope}
                onChange={(event) =>
                  setHistoryConsent(event.target.checked ? historyScope : "")
                }
              />
              I allow bounded reads of existing mail attachments from this
              selected account and folder, and private validation/enrollment
              into this collection.
            </label>
          )}
          <button
            className="button"
            type="submit"
            disabled={!valid || create.isPending}
          >
            {create.isPending ? "Preparing…" : "Create draft grant"}
          </button>
        </fieldset>
        <ErrorNotice
          error={collections.error}
          onRetry={() => void collections.refetch()}
        />
        <ErrorNotice error={create.error} />
      </form>
    </>
  );
}

function ConnectionDetail({ connectionId }: { connectionId: string }) {
  const { workspace, session, capabilities } = useWorkspace();
  const { connection, providers, collection, jobs, provider } =
    useConnectionData(connectionId);
  const client = useQueryClient();
  const navigate = useNavigate();
  const capture = useCommandScope(workspace.id);
  const [reviewed, setReviewed] = useState("");
  const [revokeReviewed, setRevokeReviewed] = useState("");
  const importIdentity = useRef<CommandIdentity | null>(null);
  const record = connection.data?.value;
  const polls = useQuery({
    queryKey: ["connection-polls", connectionId],
    enabled:
      !!record &&
      record.poll_every_minutes != null &&
      canManageConnections(workspace.role),
    queryFn: async () =>
      (
        await request<ConnectionPoll[]>(
          `/api/v1/connections/${connectionId}/polls?limit=100`,
        )
      ).value,
    refetchInterval: connectionPollingInterval(
      record,
      !!capabilities.features.connections,
    ),
  });
  const reviewScope = record
    ? connectionReviewKey(
        record,
        connection.data!.etag,
        provider,
        collection.data?.value,
      )
    : "";
  const enabled = !!capabilities.features.connections;
  const allowed = canManageConnections(workspace.role);
  const etagReady =
    !!record && connectionEtagValid(record, connection.data!.etag);
  const canActivate =
    !!record &&
    connectionCanActivate(
      record,
      provider,
      collection.data?.value,
      workspace.role,
      enabled,
    );
  const canImport =
    !!record &&
    jobs.isSuccess &&
    !jobs.error &&
    connectionCanImport(
      record,
      provider,
      collection.data?.value,
      workspace.role,
      enabled,
      jobs.data,
    );
  const stop = useMutation({
    mutationFn: async (action: "activate" | "pause" | "revoke") => {
      if (
        !record ||
        !etagReady ||
        !allowed ||
        workspace.id !== record.workspace_id
      )
        throw new Error(
          "Refresh the grant and current workspace before acting.",
        );
      if (action === "activate" && (!canActivate || reviewed !== reviewScope))
        throw new Error(
          "Review and confirm this exact current grant scope before activation.",
        );
      if (action === "revoke" && revokeReviewed !== reviewScope)
        throw new Error("Confirm permanent revocation of this current grant.");
      if (
        (action === "pause" && record.state === "PAUSED") ||
        record.state === "REVOKED"
      )
        throw new Error(
          "This action is unavailable for the current grant state.",
        );
      return changeConnectionState(
        record,
        connection.data!.etag,
        session.csrf_token,
        action,
      );
    },
    onSuccess: (result) => {
      client.setQueryData(["connection", connectionId], result);
      setReviewed("");
      setRevokeReviewed("");
      void client.invalidateQueries({
        queryKey: ["connection-polls", connectionId],
      });
      void client.invalidateQueries({
        queryKey: ["connections", result.value.workspace_id],
      });
      void jobs.refetch();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setReviewed("");
        setRevokeReviewed("");
        void connection.refetch();
      }
    },
  });
  const start = useMutation({
    mutationFn: async () => {
      if (
        !record ||
        !canImport ||
        !etagReady ||
        workspace.id !== record.workspace_id
      )
        throw new Error(
          "Refresh the active grant and import history before starting a new import.",
        );
      importIdentity.current = commandIdentity(
        importIdentity.current,
        JSON.stringify([connectionId, record.state_version, null]),
      );
      const current = capture();
      const result = await startConnectionImport(
        record,
        connection.data!.etag,
        session.csrf_token,
        importIdentity.current.key,
      );
      return { result, current };
    },
    onSuccess: ({ result, current }) => {
      importIdentity.current = null;
      client.setQueryData(["connection-import", result.value.id], result);
      void jobs.refetch();
      if (current()) navigate(`/app/connection-imports/${result.value.id}`);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409)
        void connection.refetch();
    },
  });
  if (!allowed) return <ConnectionsRestricted />;
  if (connection.isPending) return <Loading label="Loading source grant…" />;
  if (!record)
    return (
      <ErrorNotice
        error={connection.error}
        onRetry={() => void connection.refetch()}
      />
    );
  return (
    <>
      <Link className="text-link breadcrumb" to="/app/connections">
        All source grants
      </Link>
      <PageHeading
        eyebrow="IMAP SOURCE GRANT"
        title={record.name}
        action={
          <button
            className="button button-secondary"
            onClick={() => {
              void connection.refetch();
              void providers.refetch();
              void collection.refetch();
              void jobs.refetch();
              if (record.poll_every_minutes != null) void polls.refetch();
            }}
          >
            Refresh
          </button>
        }
      >
        Source imports are deliberate, bounded operations. Review the exact
        scope before activation; importing and reporting remain separate.
      </PageHeading>
      {!enabled && <ConnectionsUnavailable enabled={false} />}
      <ErrorNotice error={connection.error} />
      <ErrorNotice
        error={providers.error}
        onRetry={() => void providers.refetch()}
      />
      <ErrorNotice
        error={collection.error}
        onRetry={() => void collection.refetch()}
      />
      <section className="panel planning-form">
        <h2>Grant scope and authorization</h2>
        <ConnectionScope
          connection={record}
          provider={provider}
          collection={collection.data?.value}
        />
        {record.error_code && (
          <ErrorNotice error={new ApiError(409, record.error_code)} />
        )}
        {["DRAFT", "PAUSED"].includes(record.state) && (
          <>
            <label className="consent">
              <input
                type="checkbox"
                checked={reviewed === reviewScope}
                disabled={!canActivate || !etagReady || stop.isPending}
                onChange={(event) =>
                  setReviewed(event.target.checked ? reviewScope : "")
                }
              />
              I reviewed this source, collection policy, read start, expiry and
              limits
              {record.poll_every_minutes != null
                ? ", including its automatic polling cadence"
                : ""}
              . I authorize imports only within this exact grant.
            </label>
            <button
              className="button"
              disabled={
                !canActivate ||
                !etagReady ||
                reviewed !== reviewScope ||
                stop.isPending
              }
              onClick={() => stop.mutate("activate")}
            >
              Activate reviewed grant
            </button>
            {!canActivate && (
              <p className="field-help">
                Activation requires the current matching operator policy, active
                collection, affordable cadence, unchanged authorized role and
                unexpired grant. A changed account, policy or credential version
                requires a new reviewed grant.
              </p>
            )}
          </>
        )}
        {record.state !== "REVOKED" && (
          <div className="button-row">
            <button
              className="button button-secondary"
              disabled={
                !etagReady || stop.isPending || record.state === "PAUSED"
              }
              onClick={() => stop.mutate("pause")}
            >
              Pause imports
            </button>
          </div>
        )}
        {["PAUSED", "REVOKED", "NEEDS_AUTH"].includes(record.state) && (
          <p>
            <Link
              className="text-link"
              to={`/app/connections?replaces=${record.id}`}
            >
              Prepare a new reconnect grant
            </Link>
          </p>
        )}
        <ErrorNotice error={stop.error} />
      </section>
      <section className="panel planning-form">
        <h2>Import a bounded page</h2>
        <p>
          Read up to {record.max_messages_per_import} messages within this
          grant's byte and request budgets. Only validated compatible
          attachments are enrolled. This does not run a report or send email.
        </p>
        {record.start_mode === "new_only" && (
          <p className="field-help">
            The first import establishes a baseline without reading existing
            messages. Later imports use the stored source position.{" "}
            {record.poll_every_minutes == null
              ? "Manual mode has no automatic imports."
              : "This reviewed interval may queue new bounded imports; paused or attention-required authority needs a new explicit activation review."}{" "}
            Retries require an explicit action.
          </p>
        )}
        <button
          className="button"
          disabled={
            !canImport || !etagReady || start.isPending || stop.isPending
          }
          onClick={() => start.mutate()}
        >
          {start.isPending ? "Queuing…" : "Start import"}
        </button>
        {jobs.data?.some((job) => connectionImportActive(job.state)) && (
          <p role="status">
            An import is already active. Open its status below.
          </p>
        )}
        <ErrorNotice error={start.error} />
        {record.poll_every_minutes != null && (
          <p className="field-help">
            Manual imports share the polling request quota and can cause
            scheduled slots to skip.
          </p>
        )}
      </section>
      <section className="panel recent-runs">
        <h2>Import history</h2>
        <ErrorNotice error={jobs.error} onRetry={() => void jobs.refetch()} />
        {jobs.isPending ? (
          <Loading label="Loading import history…" />
        ) : jobs.data?.length ? (
          jobs.data.map((job) => (
            <Link to={`/app/connection-imports/${job.id}`} key={job.id}>
              <Status state={job.state} />
              <span>{shortDate(job.created_at)}</span>
              <span>{job.file_count} files</span>
              <span className="text-link">Review import</span>
            </Link>
          ))
        ) : (
          <p className="muted">No import has been requested.</p>
        )}
        <p className="field-help">Showing up to 100 imports.</p>
      </section>
      {record.poll_every_minutes != null && (
        <section className="panel" id="poll-history">
          <h2>Polling occurrences</h2>
          <ErrorNotice
            error={polls.error}
            onRetry={() => void polls.refetch()}
          />
          {polls.isPending ? (
            <Loading label="Loading polling history…" />
          ) : polls.data ? (
            <PollHistory occurrences={polls.data} />
          ) : null}
        </section>
      )}
      {record.state !== "REVOKED" && (
        <section className="panel planning-form">
          <h2>Revoke this app grant permanently</h2>
          <p>
            Revocation stops further authorized reads and fences pending work.
            Already downloaded files or enrolled inputs remain; review their
            collection separately. Revocation does not erase mailbox messages or
            operator credentials. A future connection needs a new grant and
            review.
          </p>
          <label className="consent">
            <input
              type="checkbox"
              checked={revokeReviewed === reviewScope}
              onChange={(event) =>
                setRevokeReviewed(event.target.checked ? reviewScope : "")
              }
            />
            I understand this grant cannot be reactivated after revocation.
          </label>
          <button
            className="button button-danger"
            disabled={
              !etagReady ||
              revokeReviewed !== reviewScope ||
              stop.isPending ||
              start.isPending
            }
            onClick={() => stop.mutate("revoke")}
          >
            Permanently revoke grant
          </button>
        </section>
      )}
    </>
  );
}

export function ConnectionImportPage() {
  const { jobId = "" } = useParams();
  return <ImportDetail key={jobId} jobId={jobId} />;
}
function ImportDetail({ jobId }: { jobId: string }) {
  const { workspace, session, capabilities } = useWorkspace();
  const allowed = canManageConnections(workspace.role);
  const client = useQueryClient();
  const navigate = useNavigate();
  const capture = useCommandScope(workspace.id);
  const retryIdentity = useRef<CommandIdentity | null>(null);
  const [retryReviewed, setRetryReviewed] = useState("");
  const job = useQuery({
    queryKey: ["connection-import", jobId],
    enabled: allowed,
    queryFn: () =>
      request<ConnectionImport>(`/api/v1/connection-imports/${jobId}`),
    refetchInterval: (query) =>
      query.state.data && connectionImportActive(query.state.data.value.state)
        ? 1500
        : false,
  });
  const record = job.data?.value;
  const { connection, providers, collection, jobs, provider } =
    useConnectionData(record?.connection_id ?? "");
  const files = useQuery({
    queryKey: ["connection-import-files", jobId],
    enabled: allowed && !!record,
    queryFn: async () =>
      (
        await request<ConnectionFile[]>(
          `/api/v1/connection-imports/${jobId}/files?limit=100`,
        )
      ).value,
    refetchInterval:
      record && connectionImportActive(record.state) ? 1500 : false,
  });
  useEffect(() => {
    if (record?.state_version)
      void client.invalidateQueries({
        queryKey: ["connection-import-files", jobId],
      });
  }, [record?.state_version, jobId, client]);
  const grant = connection.data?.value;
  const retryScope = JSON.stringify([
    record,
    job.data?.etag,
    grant,
    connection.data?.etag,
    provider,
    collection.data?.value,
    files.data,
  ]);
  const canRetry =
    !!record &&
    !!grant &&
    jobs.isSuccess &&
    !jobs.error &&
    files.isSuccess &&
    !files.error &&
    connectionRetryEligible(record, grant) &&
    connectionCanImport(
      grant,
      provider,
      collection.data?.value,
      workspace.role,
      !!capabilities.features.connections,
      jobs.data,
    ) &&
    connectionEtagValid(grant, connection.data!.etag);
  const retry = useMutation({
    mutationFn: async () => {
      if (
        !canRetry ||
        !grant ||
        !record ||
        retryReviewed !== retryScope ||
        workspace.id !== grant.workspace_id
      )
        throw new Error(
          "Review the failed import, existing files and current active grant before an explicit linked retry.",
        );
      retryIdentity.current = commandIdentity(
        retryIdentity.current,
        JSON.stringify([grant.id, grant.state_version, jobId]),
      );
      const current = capture();
      const result = await startConnectionImport(
        grant,
        connection.data!.etag,
        session.csrf_token,
        retryIdentity.current.key,
        jobId,
      );
      return { result, current };
    },
    onSuccess: ({ result, current }) => {
      client.setQueryData(["connection-import", result.value.id], result);
      void jobs.refetch();
      if (current()) navigate(`/app/connection-imports/${result.value.id}`);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) {
        setRetryReviewed("");
        void connection.refetch();
        void jobs.refetch();
      }
    },
  });
  const cancel = useMutation({
    mutationFn: () => {
      if (
        !record ||
        !connectionImportActive(record.state) ||
        !connectionEtagValid(record, job.data?.etag ?? null) ||
        !allowed ||
        workspace.id !== record.workspace_id
      )
        throw new Error("Refresh this active import before cancelling.");
      return cancelConnectionImport(record, job.data!.etag, session.csrf_token);
    },
    onSuccess: (result) => {
      client.setQueryData(["connection-import", jobId], result);
      void jobs.refetch();
      void files.refetch();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) void job.refetch();
    },
  });
  if (!allowed) return <ConnectionsRestricted />;
  if (job.isPending) return <Loading label="Loading import status…" />;
  if (!record)
    return <ErrorNotice error={job.error} onRetry={() => void job.refetch()} />;
  return (
    <>
      <Link
        className="text-link breadcrumb"
        to={`/app/connections/${record.connection_id}`}
      >
        Source grant and import history
      </Link>
      <PageHeading
        eyebrow="PRIVATE ATTACHMENT IMPORT"
        title="Import status"
        action={
          <button
            className="button button-secondary"
            onClick={() => {
              void job.refetch();
              void files.refetch();
              void connection.refetch();
              void jobs.refetch();
              void providers.refetch();
              void collection.refetch();
            }}
          >
            Refresh
          </button>
        }
      >
        Attachment download, validation and collection enrollment are recorded
        separately. Earlier files may remain after an interrupted import.
      </PageHeading>
      <ErrorNotice error={job.error} />
      <ConnectionImportStatus job={record} />
      {connectionImportActive(record.state) && (
        <section className="panel">
          <button
            className="button button-secondary"
            disabled={
              cancel.isPending ||
              !connectionEtagValid(record, job.data?.etag ?? null)
            }
            onClick={() => cancel.mutate()}
          >
            Cancel this import
          </button>
          <p className="field-help">
            Cancellation fences future work. It does not erase bytes already
            downloaded, undo enrollment or refund already charged request usage.
          </p>
          <ErrorNotice error={cancel.error} />
        </section>
      )}
      <ErrorNotice error={files.error} onRetry={() => void files.refetch()} />
      {files.isPending ? (
        <Loading label="Loading attachment receipts…" />
      ) : files.data ? (
        <ConnectionFileList files={files.data ?? []} />
      ) : null}
      {grant && connectionRetryEligible(record, grant) && (
        <section className="panel planning-form">
          <h2>Explicit linked retry</h2>
          <p>
            Review the earlier file receipts and current source grant first. A
            retry is a new bounded job linked to this one; source receipts
            preserve existing lineage and do not authorize arbitrary
            re-enrollment.
          </p>
          <ConnectionScope
            connection={grant}
            provider={provider}
            collection={collection.data?.value}
          />
          <ErrorNotice
            error={
              connection.error ??
              providers.error ??
              collection.error ??
              jobs.error
            }
          />
          <label className="consent">
            <input
              type="checkbox"
              disabled={!canRetry || files.isPending || !!files.error}
              checked={retryReviewed === retryScope}
              onChange={(event) =>
                setRetryReviewed(event.target.checked ? retryScope : "")
              }
            />
            I reviewed this import's receipts and the current grant, and
            explicitly request one linked retry.
          </label>
          <button
            className="button"
            disabled={
              !canRetry ||
              retryReviewed !== retryScope ||
              retry.isPending ||
              files.isPending ||
              !!files.error
            }
            onClick={() => retry.mutate()}
          >
            Start linked retry
          </button>
          {!canRetry && (
            <p className="field-help">
              Retry requires an active, unexpired grant with matching
              policy/collection and no other active import. Review the source
              grant to resolve missing setup or authorization.
            </p>
          )}
          <ErrorNotice error={retry.error} />
        </section>
      )}
      {connection.error && (
        <ErrorNotice
          error={connection.error}
          onRetry={() => void connection.refetch()}
        />
      )}
    </>
  );
}
function ConnectionsRestricted() {
  return (
    <Empty title="Connection management is restricted">
      A current workspace owner, admin or builder can manage private source
      grants and imports.
    </Empty>
  );
}
