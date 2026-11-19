import type { components, paths } from "./generated/api";
import type { InputCollection } from "./scheduling";
import { mutate } from "./api";

export type ConnectionProvider =
  components["schemas"]["ConnectionProviderView"];
export type Connection = components["schemas"]["ConnectionView"];
export type ConnectionImport = components["schemas"]["ConnectionImportView"];
export type ConnectionFile = components["schemas"]["ConnectionFileView"];
export type ConnectionPoll = components["schemas"]["ConnectionPollView"];
export type ConnectionRequest = NonNullable<
  paths["/api/v1/workspaces/{workspace_id}/connections"]["post"]["requestBody"]
>["content"]["application/json"];

export function canManageConnections(role: string): boolean {
  return ["owner", "admin", "builder"].includes(role);
}
export function connectionImportActive(state: string): boolean {
  return ["QUEUED", "RUNNING", "WAITING_SCAN", "FINALIZING"].includes(state);
}
export function connectionRetryEligible(
  job: ConnectionImport,
  connection: Connection,
): boolean {
  return (
    job.connection_id === connection.id &&
    job.workspace_id === connection.workspace_id &&
    ["FAILED", "CANCELLED", "NEEDS_ATTENTION"].includes(job.state)
  );
}
export function connectionPolicyMatches(
  connection: Connection,
  provider: ConnectionProvider | undefined,
): boolean {
  return (
    !!provider &&
    provider.provider === connection.provider &&
    provider.id === connection.policy_id &&
    provider.policy_hash === connection.policy_hash &&
    provider.source_identity === connection.source_identity &&
    provider.credential_version === connection.credential_version
  );
}
export function connectionCollectionMatches(
  connection: Connection,
  collection: InputCollection | undefined,
): boolean {
  return (
    !!collection &&
    collection.id === connection.collection_id &&
    collection.workspace_id === connection.workspace_id &&
    collection.owner_user_id === connection.owner_user_id &&
    collection.state === "ACTIVE" &&
    collection.policy_version === connection.collection_policy_version &&
    collection.policy_hash === connection.collection_policy_hash
  );
}
export function connectionScopeCurrent(
  connection: Connection,
  provider: ConnectionProvider | undefined,
  collection: InputCollection | undefined,
  role: string,
  now = Date.now(),
): boolean {
  return (
    canManageConnections(role) &&
    role === connection.authorized_role &&
    connectionPolicyMatches(connection, provider) &&
    connectionCollectionMatches(connection, collection) &&
    pollIntervalValid(provider, connection.poll_every_minutes ?? null) &&
    Date.parse(connection.expires_at) > now
  );
}
export function connectionCanActivate(
  connection: Connection,
  provider: ConnectionProvider | undefined,
  collection: InputCollection | undefined,
  role: string,
  enabled: boolean,
  now = Date.now(),
): boolean {
  return (
    enabled &&
    ["DRAFT", "PAUSED"].includes(connection.state) &&
    connectionScopeCurrent(connection, provider, collection, role, now)
  );
}
export function connectionCanImport(
  connection: Connection,
  provider: ConnectionProvider | undefined,
  collection: InputCollection | undefined,
  role: string,
  enabled: boolean,
  jobs: readonly ConnectionImport[],
  now = Date.now(),
): boolean {
  return (
    enabled &&
    connection.state === "ACTIVE" &&
    connectionScopeCurrent(connection, provider, collection, role, now) &&
    !jobs.some(
      (job) =>
        job.connection_id === connection.id &&
        !["SUCCEEDED", "FAILED", "CANCELLED", "NEEDS_ATTENTION"].includes(
          job.state,
        ),
    )
  );
}
export function connectionReviewKey(
  connection: Connection,
  etag: string | null,
  provider: ConnectionProvider | undefined,
  collection: InputCollection | undefined,
): string {
  return JSON.stringify([connection, etag, provider, collection]);
}
export function connectionEtagValid(
  connection: Pick<Connection, "state_version">,
  etag: string | null,
): boolean {
  return (
    Number.isSafeInteger(connection.state_version) &&
    connection.state_version > 0 &&
    etag === `"${connection.state_version}"`
  );
}
export function historicalReadKey(
  workspaceId: string,
  provider: ConnectionProvider | undefined,
  collection: InputCollection | undefined,
  grantDays: number,
  startMode: string,
  replaces: string | null,
  pollEveryMinutes: number | null = null,
): string {
  const scope = [
    workspaceId,
    provider,
    collection,
    grantDays,
    startMode,
    replaces,
  ];
  if (pollEveryMinutes !== null) scope.push(pollEveryMinutes);
  return JSON.stringify(scope);
}

export function pollBudget(
  requestAllowance: number,
  minutes: number,
): { pollsPerDay: number; requestsPerDay: number } | null {
  if (
    !Number.isSafeInteger(requestAllowance) ||
    requestAllowance < 1 ||
    !Number.isSafeInteger(minutes) ||
    minutes < 5 ||
    minutes > 1440
  )
    return null;
  const pollsPerDay = Math.ceil(1440 / minutes);
  const requestsPerDay = pollsPerDay * requestAllowance;
  return Number.isSafeInteger(requestsPerDay)
    ? { pollsPerDay, requestsPerDay }
    : null;
}
export function pollIntervalValid(
  provider: ConnectionProvider | undefined,
  minutes: number | null,
): boolean {
  if (minutes === null) return true;
  const minimum = provider?.minimum_poll_minutes;
  const budget = provider
    ? pollBudget(provider.request_allowance, minutes)
    : null;
  return (
    !!provider &&
    typeof minimum === "number" &&
    Number.isSafeInteger(minimum) &&
    minimum >= 5 &&
    minimum <= 1440 &&
    !!budget &&
    minutes >= minimum &&
    budget.requestsPerDay <= provider.daily_request_limit
  );
}
export function cadencePayload(
  minutes: number | null,
): Pick<ConnectionRequest, "poll_every_minutes"> {
  return minutes === null ? {} : { poll_every_minutes: minutes };
}
export function connectionPollingInterval(
  connection: Connection | undefined,
  enabled: boolean,
): number | false {
  return enabled &&
    connection?.state === "ACTIVE" &&
    connection.poll_every_minutes != null &&
    Number.isSafeInteger(connection.poll_every_minutes) &&
    connection.poll_every_minutes >= 5 &&
    connection.poll_every_minutes <= 1440
    ? 30000
    : false;
}

export function changeConnectionState(
  connection: Connection,
  etag: string | null,
  csrf: string,
  action: "activate" | "pause" | "revoke",
) {
  if (!connectionEtagValid(connection, etag))
    throw new Error(
      "Refresh this exact source grant before changing its state.",
    );
  return mutate<Connection>(
    `/api/v1/connections/${connection.id}/${action}`,
    csrf,
    action === "activate" ? { scope_hash: connection.scope_hash } : undefined,
    { token: etag! },
  );
}
export function startConnectionImport(
  connection: Connection,
  etag: string | null,
  csrf: string,
  key: string,
  retryOf: string | null = null,
) {
  if (!connectionEtagValid(connection, etag))
    throw new Error(
      "Refresh this exact source grant before requesting an import.",
    );
  return mutate<ConnectionImport>(
    `/api/v1/connections/${connection.id}/imports`,
    csrf,
    { retry_of_job_id: retryOf },
    { token: etag!, key },
  );
}
export function cancelConnectionImport(
  job: ConnectionImport,
  etag: string | null,
  csrf: string,
) {
  if (!connectionEtagValid(job, etag) || !connectionImportActive(job.state))
    throw new Error("Refresh this active import before cancelling.");
  return mutate<ConnectionImport>(
    `/api/v1/connection-imports/${job.id}/cancel`,
    csrf,
    undefined,
    { token: etag! },
  );
}
