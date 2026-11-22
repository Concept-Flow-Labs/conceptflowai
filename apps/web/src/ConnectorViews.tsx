import { useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { commandIdentity, mutate, type CommandIdentity } from "./api";
import { useWorkspace } from "./App";
import {
  connectorBase,
  connectorGrantCommand,
  connectorEffectCommand,
  connectorReviewKey,
  connectorScope,
  effectPending,
  effectReviewKey,
  type ConnectorConnection,
  type ConnectorEffect,
  type ConnectorOperation,
} from "./connectors";
import { ErrorNotice, shortDate, Status } from "./ui";
import { useCommandScope } from "./useCommandScope";

export function PrivateJson({ value }: { value: unknown }) {
  return <pre className="connector-json">{JSON.stringify(value, null, 2)}</pre>;
}
export function OperationDetails({
  operation,
}: {
  operation: ConnectorOperation;
}) {
  return (
    <details className="connector-operation">
      <summary>
        <strong>{operation.label}</strong>
        <span className="muted">
          {operation.operation_id} · v{operation.version}
        </span>
        <Status
          state={
            operation.implementation_state === "implemented"
              ? "AVAILABLE"
              : "CONTRACT"
          }
        />
        <span>
          {operation.effect === "write" ? "Approval required" : "Read"}
        </span>
      </summary>
      <p>{operation.description}</p>
      <dl className="detail-grid">
        <div>
          <dt>Authentication</dt>
          <dd>{operation.auth_modes.join(", ")}</dd>
        </div>
        <div>
          <dt>Requests per operation</dt>
          <dd>At most {operation.limits.max_requests}</dd>
        </div>
        <div>
          <dt>Page size limit</dt>
          <dd>{operation.limits.max_page_items}</dd>
        </div>
        <div>
          <dt>Response limit</dt>
          <dd>{Math.floor(operation.limits.max_response_bytes / 1024)} KiB</dd>
        </div>
      </dl>
      <p>{operation.pagination_notes}</p>
      <p>{operation.replay_notes}</p>
      {!!operation.scope_alternatives.length && (
        <p className="field-help">
          Scope alternatives:{" "}
          {operation.scope_alternatives
            .map((set) => set.join(" + "))
            .join(" OR ")}
          .
        </p>
      )}
      <p className="field-help">
        Exact resource groups:{" "}
        {operation.resource_fields.join(", ") ||
          "configured origin and request policy"}
        .
      </p>
      <details>
        <summary>Argument contract and default result</summary>
        <h4>Arguments</h4>
        <PrivateJson value={operation.input_schema} />
        <h4>Default result schema</h4>
        <PrivateJson value={operation.output_schema} />
      </details>
      <a
        className="text-link"
        href={operation.docs_url}
        target="_blank"
        rel="noreferrer"
      >
        Provider documentation ↗
      </a>
    </details>
  );
}
export function ConnectorGrant({
  connection,
  enabled,
}: {
  connection: ConnectorConnection;
  enabled: boolean;
}) {
  const { workspace, session } = useWorkspace();
  const client = useQueryClient();
  const capture = useCommandScope(workspace.id);
  const [reviewed, setReviewed] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const review = connectorReviewKey(connection);
  const command = useMutation({
    mutationFn: async (action: "activate" | "pause" | "revoke") => {
      const isCurrent = capture();
      const body = connectorGrantCommand(connection, action, reviewed);
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspace.id, connection.id, action, body]),
      );
      await mutate<ConnectorConnection>(
        `${connectorBase(workspace.id)}/${connection.id}/${action}`,
        session.csrf_token,
        body,
        { key: identity.current.key, token: `"${connection.state_version}"` },
      );
      return isCurrent;
    },
    onSuccess: async (isCurrent) => {
      if (isCurrent()) {
        setReviewed("");
        await client.invalidateQueries({
          queryKey: ["connector-connections", workspace.id],
        });
      }
    },
  });
  const oauth = useMutation({
    mutationFn: async () => {
      const value = (
        await mutate<{ authorization_url: string }>(
          `${connectorBase(workspace.id)}/${connection.id}/oauth/start`,
          session.csrf_token,
        )
      ).value;
      const url = new URL(value.authorization_url);
      if (url.protocol !== "https:" || url.username || url.password)
        throw new Error("The provider authorization link is unavailable.");
      window.location.assign(url.href);
    },
  });
  const expired = Date.parse(connection.expires_at) <= Date.now();
  return (
    <article className="panel connector-grant">
      <div className="panel-heading">
        <h3>{connection.name}</h3>
        <Status state={connection.state} />
      </div>
      <p>
        {connection.provider} · expires {shortDate(connection.expires_at)} ·
        credential version {connection.credential_version}
      </p>
      <details>
        <summary>Review exact account scope</summary>
        <PrivateJson value={connectorScope(connection)} />
        <p className="field-help">
          Scope fingerprint: {connection.scope_hash}. Account: {connection.id}.
        </p>
      </details>
      {connection.error_code && <p role="alert">{connection.error_code}</p>}
      {connection.state !== "REVOKED" && (
        <>
          {["DRAFT", "PAUSED"].includes(connection.state) && (
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={reviewed === review}
                onChange={(event) =>
                  setReviewed(event.target.checked ? review : "")
                }
                disabled={!enabled || expired || command.isPending}
              />
              I reviewed these exact operations, resources, fields, expiry and
              request limits.
            </label>
          )}
          <div className="button-row">
            {connection.credential_source === "oauth" &&
              connection.state === "DRAFT" && (
                <button
                  className="button button-secondary"
                  disabled={!enabled || oauth.isPending}
                  onClick={() => oauth.mutate()}
                >
                  Sign in with provider
                </button>
              )}
            {["DRAFT", "PAUSED"].includes(connection.state) && (
              <button
                className="button"
                disabled={
                  !enabled ||
                  expired ||
                  reviewed !== review ||
                  command.isPending
                }
                onClick={() => command.mutate("activate")}
              >
                Activate account grant
              </button>
            )}
            {connection.state === "ACTIVE" && (
              <button
                className="button button-secondary"
                disabled={command.isPending}
                onClick={() => command.mutate("pause")}
              >
                Pause grant
              </button>
            )}
            <button
              className="button button-secondary"
              disabled={command.isPending}
              onClick={() => command.mutate("revoke")}
            >
              Revoke grant
            </button>
          </div>
        </>
      )}
      <ErrorNotice
        error={command.error || oauth.error}
        onRetry={() =>
          void client.invalidateQueries({
            queryKey: ["connector-connections", workspace.id],
          })
        }
      />
    </article>
  );
}
export function ConnectorEffectReview({
  effect,
  approvalDisabled = false,
}: {
  effect: ConnectorEffect;
  approvalDisabled?: boolean;
}) {
  const { workspace, session } = useWorkspace();
  const client = useQueryClient();
  const capture = useCommandScope(workspace.id);
  const [reviewed, setReviewed] = useState("");
  const identity = useRef<CommandIdentity | null>(null);
  const review = effectReviewKey(effect);
  const command = useMutation({
    mutationFn: async (action: "approve" | "deny") => {
      const isCurrent = capture();
      const body = connectorEffectCommand(effect, action, reviewed);
      identity.current = commandIdentity(
        identity.current,
        JSON.stringify([workspace.id, effect.id, action, body]),
      );
      await mutate(
        `/api/v1/workspaces/${workspace.id}/connector-effects/${effect.id}/${action}`,
        session.csrf_token,
        body,
        { key: identity.current.key, token: `"${effect.state_version}"` },
      );
      return isCurrent;
    },
    onSuccess: async (isCurrent) => {
      if (isCurrent()) {
        setReviewed("");
        await Promise.all([
          client.invalidateQueries({
            queryKey: ["connector-effects", workspace.id],
          }),
          client.invalidateQueries({ queryKey: ["run", effect.run_id] }),
          client.invalidateQueries({ queryKey: ["run-steps", effect.run_id] }),
        ]);
      }
    },
  });
  return (
    <article className="connector-effect">
      <div className="panel-heading">
        <h3>
          {effect.operation_id} · {effect.node_id}
        </h3>
        <Status state={effect.state} />
      </div>
      <p>
        Account {effect.connection_id} · grant version{" "}
        {effect.connection_version} · expires {shortDate(effect.expires_at)}.
      </p>
      <h4>Exact external request</h4>
      <PrivateJson value={effect.arguments} />
      <details>
        <summary>Result contract and approval fingerprints</summary>
        <PrivateJson
          value={{
            output_schema: effect.output_schema,
            result_pointer: effect.result_pointer,
            scope_hash: effect.scope_hash,
            policy_hash: effect.policy_hash,
            catalog_hash: effect.catalog_hash,
            request_hash: effect.request_hash,
          }}
        />
      </details>
      {effectPending(effect) && (
        <>
          <label className="checkbox-label">
            <input
              type="checkbox"
              disabled={approvalDisabled || command.isPending}
              checked={reviewed === review}
              onChange={(event) =>
                setReviewed(event.target.checked ? review : "")
              }
            />
            I approve this exact request and destination account. This
            authorizes one external action.
          </label>
          <div className="button-row">
            <button
              className="button"
              disabled={
                approvalDisabled ||
                reviewed !== review ||
                command.isPending ||
                Date.parse(effect.expires_at) <= Date.now()
              }
              onClick={() => command.mutate("approve")}
            >
              Approve external action
            </button>
            <button
              className="button button-secondary"
              disabled={command.isPending}
              onClick={() => command.mutate("deny")}
            >
              Deny action
            </button>
          </div>
        </>
      )}
      {effect.state === "UNKNOWN" && (
        <p className="notice" role="alert">
          The provider may have applied this action. Check the destination
          before creating a new run; this request will not be replayed
          automatically.
        </p>
      )}
      {effect.error_code && <p role="alert">{effect.error_code}</p>}
      <ErrorNotice
        error={command.error}
        onRetry={() =>
          void client.invalidateQueries({
            queryKey: ["connector-effects", workspace.id],
          })
        }
      />
    </article>
  );
}
