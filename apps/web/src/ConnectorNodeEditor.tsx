import { useState, type FormEvent } from "react";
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
}: {
  node: WorkflowNode;
  definition: WorkflowDefinition;
  disabled: boolean;
  onApply: (operations: GraphOperation[]) => void;
  onDirty: (dirty: boolean) => void;
}) {
  const { workspace, session } = useWorkspace();
  const alias = String(node.config.connection_alias);
  const [operationId, setOperationId] = useState(
    String(node.config.operation_id),
  );
  const [connectionId, setConnectionId] = useState(
    definition.connection_bindings[alias] ?? "",
  );
  const [input, setInput] = useState(
    JSON.stringify(node.config.input_schema, null, 2),
  );
  const [output, setOutput] = useState(
    JSON.stringify(node.config.output_schema, null, 2),
  );
  const [pointer, setPointer] = useState(
    String(node.config.result_pointer ?? ""),
  );
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const entry =
    node.id === definition.entry_node_id &&
    node.inputs.value?.source === "input" &&
    node.inputs.value.pointer === "";
  const [useAsInput, setUseAsInput] = useState(entry);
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
  const account = accounts.data?.find((value) => value.id === connectionId);
  function change(action: () => void) {
    action();
    setDirty(true);
    onDirty(true);
    setError(null);
  }
  function choose(id: string) {
    const selected = catalog.data?.operations.find(
      (value) => value.operation_id === id,
    );
    if (!selected) return;
    change(() => {
      setOperationId(id);
      setInput(
        JSON.stringify(connectorInputSchema(selected.input_schema), null, 2),
      );
      setOutput(JSON.stringify(selected.output_schema, null, 2));
      setPointer(selected.result_pointer);
      if (account?.provider !== selected.provider) setConnectionId("");
    });
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    try {
      const inputSchema = parseJson(input),
        outputSchema = parseJson(output);
      if (
        !operation ||
        !schemaValid(inputSchema) ||
        !schemaValid(outputSchema) ||
        !isSchemaAssignable(inputSchema, operation.input_schema)
      )
        throw new Error(
          "Declare closed argument and result schemas. Arguments must fit the selected operation contract.",
        );
      if (!/^(?:\/(?:[^~/]|~[01])*)*$/.test(pointer) || pointer.length > 1000)
        throw new Error("Use a valid JSON pointer within 1000 characters.");
      if (
        connectionId &&
        (!account || !connectorUsable(account, operation.provider))
      )
        throw new Error(
          "Choose an active, unexpired account for this provider.",
        );
      const allowed = account?.permissions.allowed_operations;
      if (
        connectionId &&
        (!Array.isArray(allowed) || !allowed.includes(operationId))
      )
        throw new Error(
          "This account grant does not allow the selected operation.",
        );
      const operations = connectorConfigurationOperations(
        definition,
        node.id,
        {
          operation_id: operationId,
          connection_alias: alias,
          input_schema: inputSchema,
          output_schema: outputSchema,
          result_pointer: pointer,
        },
        connectionId,
      );
      if (entry && useAsInput)
        operations.push({ op: "set_input_schema", schema: inputSchema });
      onApply(operations);
      setDirty(false);
      onDirty(false);
    } catch (failure) {
      setError(failure);
    }
  }
  return (
    <form
      className="node-config-form"
      aria-label="Connection settings"
      onSubmit={submit}
    >
      <fieldset disabled={disabled}>
        {catalog.isPending && <Loading label="Loading operations…" />}
        <label>
          Connector
          <select
            value={operationId}
            onChange={(event) => choose(event.target.value)}
          >
            <option value="">Choose a connector operation</option>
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
            <button className="button button-small" disabled={!dirty}>
              Apply connection
            </button>
            <label>
              Approved account
              <select
                value={connectionId}
                onChange={(event) =>
                  change(() => setConnectionId(event.target.value))
                }
              >
                <option value="">Choose active account</option>
                {accounts.data
                  ?.filter((value) => value.provider === operation?.provider)
                  .map((value) => (
                    <option
                      key={value.id}
                      value={value.id}
                      disabled={
                        !connectorUsable(value, operation?.provider ?? "")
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
                onChange={(value) => change(() => setInput(value))}
                disabled={disabled}
                objectOnly
              />
              <SchemaEditor
                id={`connector-output-${node.id}`}
                label="Connector result schema"
                text={output}
                onChange={(value) => change(() => setOutput(value))}
                disabled={disabled}
              />
              <label>
                Result JSON pointer
                <input
                  value={pointer}
                  maxLength={1000}
                  onChange={(event) =>
                    change(() => setPointer(event.target.value))
                  }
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
                      change(() => setUseAsInput(event.target.checked))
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
    </form>
  );
}
