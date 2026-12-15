import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { isSchemaAssignable } from "@conceptflowai/workflow-schema/compatibility";
import { request } from "./api";
import { useWorkspace } from "./App";
import {
  connectorBase,
  connectorInputSchema,
  connectorUsable,
  type ConnectorCatalog,
  type ConnectorConnection,
} from "./connectors";
import { SchemaEditor } from "./FunctionFields";
import { parseJson, schemaValid } from "./functionSchemas";
import type { GraphOperation, WorkflowNode } from "./graph";
import { connectorConfigurationOperations } from "./graphCommands";
import { OperationDetails } from "./ConnectorViews";
import { ErrorNotice, Loading } from "./ui";

export function ConnectorNodeEditor({
  node,
  definition,
  disabled,
  onApply,
  onDirty,
  onAdapt,
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onApply: (operations: GraphOperation[]) => void;
  onAdapt?: () => void;
  onDirty: (dirty: boolean) => void;
}) {
  const { workspace, session } = useWorkspace();
  const alias = String(node.config.connection_alias);
  const entry =
    node.id === definition.entry_node_id &&
    node.inputs.value?.source === "input" &&
    node.inputs.value.pointer === "";
  const saved = {
    operationId: String(node.config.operation_id),
    connectionId: definition.connection_bindings[alias] ?? "",
    input: JSON.stringify(node.config.input_schema, null, 2),
    output: JSON.stringify(node.config.output_schema, null, 2),
    pointer: String(node.config.result_pointer ?? ""),
    useAsInput: entry,
  };
  const [draft, setDraft] = useState(saved);
  const { operationId, connectionId, input, output, pointer, useAsInput } =
    draft;
  const [error, setError] = useState<unknown>(null);
  const catalog = useQuery({
    queryKey: ["connector-catalog"],
    queryFn: async () =>
      (await request<ConnectorCatalog>("/api/v1/connector-catalog")).value,
  });
  const accounts = useQuery({
    queryKey: ["connector-connections", workspace.id, session.user_id],
    queryFn: async () =>
      (
        await request<{ connections: ConnectorConnection[] }>(
          connectorBase(workspace.id),
        )
      ).value.connections,
  });
  const operation = catalog.data?.operations.find(
    (value) => value.operation_id === operationId,
  );
  function choose(id: string) {
    const selected = catalog.data?.operations.find(
      (value) => value.operation_id === id,
    );
    if (!selected) return;
    const account = accounts.data?.find((value) => value.id === connectionId);
    edit({
      operationId: id,
      connectionId:
        account &&
        connectorUsable(account, selected.provider) &&
        Array.isArray(account.permissions.allowed_operations) &&
        account.permissions.allowed_operations.includes(id)
          ? account.id
          : "",
      input: JSON.stringify(
        connectorInputSchema(selected.input_schema),
        null,
        2,
      ),
      output: JSON.stringify(selected.output_schema, null, 2),
      pointer: selected.result_pointer,
    });
  }
  function edit(changes: Partial<typeof draft>) {
    const next = { ...draft, ...changes };
    const operation = catalog.data?.operations.find(
      (value) => value.operation_id === next.operationId,
    );
    setDraft(next);
    try {
      const inputSchema = parseJson(next.input);
      const outputSchema = parseJson(next.output);
      if (
        !operation ||
        !schemaValid(inputSchema) ||
        !schemaValid(outputSchema) ||
        !isSchemaAssignable(inputSchema, operation.input_schema)
      )
        throw new Error(
          "Declare closed argument and result schemas. Arguments must fit the selected operation contract.",
        );
      if (
        !/^(?:\/(?:[^~/]|~[01])*)*$/.test(next.pointer) ||
        next.pointer.length > 1000
      )
        throw new Error("Use a valid JSON pointer within 1000 characters.");
      const account = accounts.data?.find(
        (value) => value.id === next.connectionId,
      );
      if (
        next.connectionId &&
        (!account ||
          !connectorUsable(account, operation.provider) ||
          !Array.isArray(account.permissions.allowed_operations) ||
          !account.permissions.allowed_operations.includes(next.operationId))
      )
        throw new Error(
          "Choose an active account with a grant for this operation.",
        );
      const operations = connectorConfigurationOperations(
        definition,
        node.id,
        {
          operation_id: next.operationId,
          connection_alias: alias,
          input_schema: inputSchema,
          output_schema: outputSchema,
          result_pointer: next.pointer,
        },
        next.connectionId,
      );
      if (
        entry &&
        next.useAsInput &&
        (next.input !== saved.input || changes.useAsInput === true)
      )
        operations.push({ op: "set_input_schema", schema: inputSchema });
      onApply(operations);
      setError(null);
      onDirty(false);
    } catch (failure) {
      setError(failure);
      onDirty(true);
    }
  }
  return (
    <div className="node-config-form" aria-label="Connection settings">
      <fieldset disabled={disabled}>
        {catalog.isPending && <Loading label="Loading operations…" />}
        <label>
          Connector
          <select
            value={operationId}
            onChange={(event) => choose(event.target.value)}
          >
            <option value="" disabled>
              Choose a connector operation
            </option>
            {catalog.data?.providers.map((provider) => (
              <optgroup key={provider.id} label={provider.label}>
                {catalog.data.operations
                  .filter((item) => item.provider === provider.id)
                  .map((value) => (
                    <option
                      key={value.operation_id}
                      value={value.operation_id}
                      disabled={
                        value.implementation_state !== "implemented" &&
                        value.operation_id !== operationId
                      }
                    >
                      {value.label} · {value.effect}
                      {value.implementation_state !== "implemented"
                        ? " · contract only"
                        : ""}
                    </option>
                  ))}
              </optgroup>
            ))}
          </select>
        </label>
        {operation && (
          <>
            <label>
              Approved account
              <select
                value={connectionId}
                onChange={(event) => edit({ connectionId: event.target.value })}
              >
                <option value="">Choose active account</option>
                {accounts.data
                  ?.filter((value) => value.provider === operation?.provider)
                  .map((value) => (
                    <option
                      key={value.id}
                      value={value.id}
                      disabled={
                        !connectorUsable(value, operation.provider) ||
                        !Array.isArray(value.permissions.allowed_operations) ||
                        !value.permissions.allowed_operations.includes(
                          operationId,
                        )
                      }
                    >
                      {value.name} · {value.state}
                    </option>
                  ))}
              </select>
            </label>
            <a
              className="text-link"
              href="/app/connectors"
              target="_blank"
              rel="noreferrer"
            >
              Manage account grants ↗
            </a>
            {!connectionId && (
              <p className="field-help">
                You can save this unbound draft. Choose an active account before
                publication or running.
              </p>
            )}
            <details>
              <summary>Connector schemas and options</summary>
              <SchemaEditor
                id={`connector-input-${node.id}`}
                label="Connector argument schema"
                text={input}
                onChange={(value) => edit({ input: value })}
                disabled={disabled}
                objectOnly
              />
              <SchemaEditor
                id={`connector-output-${node.id}`}
                label="Connector result schema"
                text={output}
                onChange={(value) => edit({ output: value })}
                disabled={disabled}
              />
              <label>
                Result JSON pointer
                <input
                  value={pointer}
                  maxLength={1000}
                  onChange={(event) => edit({ pointer: event.target.value })}
                  placeholder="Whole normalized result"
                />
              </label>
              <p className="field-help">
                Start with the operation's default result. To consume additional
                CRM/database fields, explicitly declare their types; undeclared
                fields are dropped. A pointer selects a nested provider result
                before projection.
              </p>
              {entry && (
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    checked={useAsInput}
                    onChange={(event) =>
                      edit({ useAsInput: event.target.checked })
                    }
                  />
                  Use this argument contract as the workflow input schema.
                </label>
              )}
              <OperationDetails operation={operation} />
            </details>
            {operation?.effect === "write" && (
              <p className="notice">
                This step waits for approval of the exact request during the
                run. Approval is separate from activating the account grant.
              </p>
            )}
          </>
        )}
      </fieldset>
      <ErrorNotice error={error || catalog.error || accounts.error} />
      {error ? (
        <button
          type="button"
          className="text-link"
          disabled={disabled}
          onClick={() => {
            setDraft(saved);
            setError(null);
            onDirty(false);
          }}
        >
          Discard invalid edit
        </button>
      ) : (
        onAdapt && (
          <button
            type="button"
            className="button button-small button-secondary"
            disabled={disabled}
            onClick={onAdapt}
          >
            Match connected schemas
          </button>
        )
      )}
    </div>
  );
}
