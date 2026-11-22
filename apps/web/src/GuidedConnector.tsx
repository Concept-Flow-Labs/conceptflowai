import { useQuery } from "@tanstack/react-query";
import { useWorkspace } from "./App";
import { request } from "./api";
import {
  connectorBase,
  connectorUsable,
  type ConnectorConnection,
} from "./connectors";
import { approvedEndpoint } from "./guidedWorkflow";
import { ErrorNotice } from "./ui";

export type ConnectorDetails = { url: string; account: string };

export function safeEndpointText(value: string) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" &&
      !url.username &&
      !url.password &&
      !url.search &&
      !url.hash
      ? url.href
      : "";
  } catch {
    return "";
  }
}

export function GuidedConnector({
  value,
  onChange,
  onSave,
  disabled,
}: {
  value: ConnectorDetails;
  onChange: (value: ConnectorDetails) => void;
  onSave: (path: string, account: string) => void;
  disabled: boolean;
}) {
  const { workspace, session } = useWorkspace();
  const accounts = useQuery({
    queryKey: ["connector-connections", workspace.id, session.user_id],
    queryFn: async () =>
      (
        await request<{ connections: ConnectorConnection[] }>(
          connectorBase(workspace.id),
        )
      ).value.connections,
  });
  const usable =
    accounts.data?.filter(
      (account) =>
        connectorUsable(account, "http") &&
        Array.isArray(account.permissions.allowed_operations) &&
        account.permissions.allowed_operations.includes("http.get_json"),
    ) ?? [];
  const selected = usable.find((account) => account.id === value.account);
  const path = selected && approvedEndpoint(value.url, selected.permissions);
  return (
    <form
      className="guided-node"
      onSubmit={(event) => {
        event.preventDefault();
        if (path && selected) onSave(path, selected.id);
      }}
    >
      <h2>Connector node</h2>
      <label>
        Approved account
        <select
          required
          disabled={disabled || accounts.isPending}
          value={value.account}
          onChange={(event) =>
            onChange({ ...value, account: event.target.value })
          }
        >
          <option value="">Choose credentials</option>
          {usable.map((account) => (
            <option key={account.id} value={account.id}>
              {account.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        HTTPS URL
        <input
          type="url"
          required
          maxLength={2048}
          disabled={disabled}
          value={value.url}
          onChange={(event) => onChange({ ...value, url: event.target.value })}
        />
      </label>
      {accounts.isSuccess && !usable.length && (
        <p role="alert">
          An approved HTTPS account is required. Set one up under Connectors.
        </p>
      )}
      {selected && value.url && !path && (
        <p role="alert">
          Enter an HTTPS URL approved for this account. Use the exact origin and
          path.
        </p>
      )}
      <ErrorNotice error={accounts.error} />
      <button className="button" disabled={disabled || !path}>
        Save node
      </button>
    </form>
  );
}
