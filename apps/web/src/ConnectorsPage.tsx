import { useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useWorkspace } from "./App";
import { commandIdentity, mutate, request, type CommandIdentity } from "./api";
import { canManageConnections } from "./connections";
import {
  connectorBase,
  connectorsEnabled,
  connectorScope,
  type ConnectorCatalog,
  type ConnectorConnection,
  type ConnectorPolicy,
} from "./connectors";
import {
  ConnectorGrant,
  OperationDetails,
  PrivateJson,
} from "./ConnectorViews";
import { useCommandScope } from "./useCommandScope";
import { Empty, ErrorNotice, Loading, PageHeading } from "./ui";

export function ConnectorsPage() {
  const { workspace, session } = useWorkspace();
  return <ConnectorLibrary key={`${workspace.id}:${session.user_id}`} />;
}
function ConnectorLibrary() {
  const { workspace, session, capabilities } = useWorkspace();
  const client = useQueryClient();
  const capture = useCommandScope(workspace.id);
  const identity = useRef<CommandIdentity | null>(null);
  const [provider, setProvider] = useState("");
  const [search, setSearch] = useState("");
  const [policyId, setPolicyId] = useState("");
  const [name, setName] = useState("");
  const [source, setSource] = useState<"operator" | "oauth">("operator");
  const allowed = canManageConnections(workspace.role);
  const enabled = connectorsEnabled(capabilities);
  const catalog = useQuery({
    queryKey: ["connector-catalog"],
    queryFn: async () =>
      (await request<ConnectorCatalog>("/api/v1/connector-catalog")).value,
  });
  const policies = useQuery({
    queryKey: ["connector-policies", workspace.id, session.user_id],
    enabled: allowed && enabled,
    queryFn: async () =>
      (
        await request<{ policies: ConnectorPolicy[] }>(
          `/api/v1/workspaces/${workspace.id}/connector-policies`,
        )
      ).value.policies,
  });
  const connections = useQuery({
    queryKey: ["connector-connections", workspace.id, session.user_id],
    enabled: allowed,
    queryFn: async () =>
      (
        await request<{ connections: ConnectorConnection[] }>(
          connectorBase(workspace.id),
        )
      ).value.connections,
  });
  const selected = policies.data?.find((value) => value.id === policyId);
  const create = useMutation({
    mutationFn: async () => {
      if (!selected || !name.trim())
        throw new Error(
          "Choose a configured policy and name the account grant.",
        );
      const isCurrent = capture();
      const body = {
        name: name.trim(),
        policy_id: policyId,
        credential_source: source,
        expires_at: null,
      };
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspace.id, body]),
      );
      await mutate(connectorBase(workspace.id), session.csrf_token, body, {
        key: identity.current.key,
      });
      return isCurrent;
    },
    onSuccess: async (isCurrent) => {
      if (isCurrent()) {
        setName("");
        identity.current = null;
        await client.invalidateQueries({
          queryKey: ["connector-connections", workspace.id],
        });
      }
    },
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }
  const operations =
    catalog.data?.operations.filter(
      (operation) =>
        (!provider || operation.provider === provider) &&
        `${operation.label} ${operation.operation_id} ${operation.description}`
          .toLowerCase()
          .includes(search.toLowerCase()),
    ) ?? [];
  return (
    <>
      <PageHeading
        eyebrow="WORKFLOW INTEGRATIONS"
        title="Connectors"
        action={
          <Link className="button button-secondary" to="/app/connections">
            IMAP attachment imports
          </Link>
        }
      >
        Browse versioned operations, review their capabilities and grant access
        to approved accounts. Canvas steps receive typed JSON; external changes
        require exact request approval.
      </PageHeading>
      {!enabled && (
        <p className="notice" role="status">
          Connector execution is disabled in this deployment. The catalog
          remains available; existing grants can be reviewed, paused or revoked.
        </p>
      )}
      <section className="panel" aria-label="Connector catalog">
        <div className="panel-heading">
          <h2>Operation catalog</h2>
          <span className="muted">
            {catalog.data?.providers.length ?? 0} provider families ·{" "}
            {catalog.data?.operations.length ?? 0} operations
          </span>
        </div>
        <div className="connector-filters">
          <label>
            Provider family
            <select
              value={provider}
              onChange={(event) => setProvider(event.target.value)}
            >
              <option value="">All providers</option>
              {catalog.data?.providers.map((value) => (
                <option key={value.id} value={value.id}>
                  {value.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Find an operation
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search capabilities"
            />
          </label>
        </div>
        {catalog.isPending && <Loading label="Loading connector catalog…" />}
        <ErrorNotice
          error={catalog.error}
          onRetry={() => void catalog.refetch()}
        />
        {catalog.data && !operations.length && (
          <Empty title="No matching operations">
            Choose another provider or search term.
          </Empty>
        )}
        {operations.map((operation) => (
          <OperationDetails
            key={`${operation.operation_id}:${operation.version}`}
            operation={operation}
          />
        ))}
        <p className="field-help">
          Available operations have a registered implementation; account policy,
          credentials and deployment support are also required. Contract entries
          cannot execute. Requests use bounded pages without hidden pagination.
          Deletes are not included.
        </p>
      </section>
      {allowed ? (
        <>
          <section className="panel" aria-label="Create connector account">
            <h2>Account grants</h2>
            <p>
              Create a draft grant from an operator-reviewed policy. Review its
              exact scope before activation. Credentials stay outside the
              workflow and Canvas.
            </p>
            {enabled && (
              <form onSubmit={submit}>
                <fieldset disabled={create.isPending}>
                  <div className="connector-filters">
                    <label>
                      Account name
                      <input
                        value={name}
                        maxLength={100}
                        onChange={(event) => setName(event.target.value)}
                        placeholder="Name this approved account"
                      />
                    </label>
                    <label>
                      Configured policy
                      <select
                        value={policyId}
                        onChange={(event) => {
                          setPolicyId(event.target.value);
                          setSource("operator");
                        }}
                      >
                        <option value="">Choose account policy</option>
                        {policies.data?.map((value) => (
                          <option key={value.id} value={value.id}>
                            {value.label} · {value.provider}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  {selected?.auth_mode === "oauth2" && (
                    <label>
                      Credential source
                      <select
                        value={source}
                        onChange={(event) =>
                          setSource(event.target.value as "operator" | "oauth")
                        }
                      >
                        <option value="operator">
                          Operator-configured credentials
                        </option>
                        <option value="oauth">
                          Sign in with provider (OAuth)
                        </option>
                      </select>
                    </label>
                  )}
                  {selected && (
                    <details>
                      <summary>Review configured policy</summary>
                      <PrivateJson value={connectorScope(selected)} />
                    </details>
                  )}
                  <button
                    className="button"
                    disabled={!selected || !name.trim()}
                  >
                    Create draft account grant
                  </button>
                </fieldset>
              </form>
            )}
            {enabled &&
              !policies.isPending &&
              !policies.data?.length &&
              !policies.error && (
                <p className="notice">
                  No account policies are configured for your account. Ask the
                  operator to register an exact provider, resource/field scope
                  and credential source.
                </p>
              )}
            <ErrorNotice
              error={policies.error || create.error}
              onRetry={() => void policies.refetch()}
            />
          </section>
          {connections.isPending && <Loading label="Loading account grants…" />}
          <ErrorNotice
            error={connections.error}
            onRetry={() => void connections.refetch()}
          />
          {connections.data?.map((connection) => (
            <ConnectorGrant
              key={connection.id}
              connection={connection}
              enabled={enabled}
            />
          ))}
          {connections.data?.length === 0 && (
            <Empty title="No connector account grants yet">
              Create a draft grant to connect workflow steps with approved
              resources.
            </Empty>
          )}
        </>
      ) : (
        <p className="notice">
          Account grants require an owner, administrator or builder role. The
          catalog is available for review.
        </p>
      )}
    </>
  );
}
