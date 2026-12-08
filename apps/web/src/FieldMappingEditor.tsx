import { useState } from "react";
import { fieldMappingSchema } from "@conceptflowai/workflow-schema/compatibility";
import { isObject } from "./functionSchemas";
import type { WorkflowNode } from "./graph";

type Mapping = { source: string; target: string };

export function FieldMappingEditor({
  node,
  disabled,
  onSave,
  onDirty,
}: {
  node: WorkflowNode;
  disabled: boolean;
  onSave: (fields: Mapping[]) => void;
  onDirty: (dirty: boolean) => void;
}) {
  const input = node.config.input_schema;
  const available =
    isObject(input) && input.type === "object" && isObject(input.properties)
      ? Object.keys(input.properties)
      : [];
  const saved = Array.isArray(node.config.fields)
    ? node.config.fields.flatMap((field) =>
        isObject(field) &&
        typeof field.source === "string" &&
        typeof field.target === "string"
          ? [{ source: field.source, target: field.target }]
          : [],
      )
    : [];
  const [mappings, setMappings] = useState<Mapping[]>(saved);
  const configured = saved.length > 0;
  const dirty = JSON.stringify(mappings) !== JSON.stringify(saved);
  function edit(fields: Mapping[]) {
    setMappings(fields);
    onDirty(JSON.stringify(fields) !== JSON.stringify(saved));
  }
  function save(fields: Mapping[]) {
    setMappings(fields);
    onDirty(false);
    onSave(fields);
  }
  const valid = !!fieldMappingSchema({ input_schema: input, fields: mappings });
  return (
    <details className="node-config-form">
      <summary>Field mapping</summary>
      <p className="field-help">
        {configured
          ? "This step returns the fields you selected."
          : "Automatic mapping passes the input through unchanged."}
      </p>
      {available.length > 0 && (
        <form
          className="node-config-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (valid && !disabled) save(mappings);
          }}
        >
          <p className="field-help">
            Select fields only when you want to keep or rename specific ones.
          </p>
          {mappings.map(({ source, target }, index) => (
            <div className="settings-row" key={index}>
              <label>
                Input field
                <select
                  value={source}
                  disabled={disabled}
                  onChange={(event) =>
                    edit(
                      mappings.map((row, i) =>
                        i === index
                          ? {
                              ...row,
                              source: event.target.value,
                              target:
                                row.target === row.source
                                  ? event.target.value
                                  : row.target,
                            }
                          : row,
                      ),
                    )
                  }
                >
                  {!available.includes(source) && (
                    <option value={source}>{source} (unavailable)</option>
                  )}
                  {available.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Output name
                <input
                  value={target}
                  required
                  maxLength={128}
                  disabled={disabled}
                  onChange={(event) =>
                    edit(
                      mappings.map((row, i) =>
                        i === index
                          ? { ...row, target: event.target.value }
                          : row,
                      ),
                    )
                  }
                />
              </label>
              <button
                type="button"
                className="button button-small button-secondary"
                disabled={disabled}
                onClick={() => edit(mappings.filter((_, i) => i !== index))}
              >
                Remove field
              </button>
            </div>
          ))}
          {!valid && (
            <p role="alert">
              Choose available input fields and distinct output names.
            </p>
          )}
          <div className="button-row">
            <button
              className="button button-small button-secondary"
              type="button"
              disabled={disabled || mappings.length >= 100}
              onClick={() => {
                const next = available.find(
                  (name) => !mappings.some((row) => row.target === name),
                );
                edit([
                  ...mappings,
                  { source: next ?? available[0], target: next ?? "" },
                ]);
              }}
            >
              Add field
            </button>
            {dirty && mappings.length > 0 && (
              <button
                className="button button-small"
                disabled={disabled || !valid}
              >
                Save mapping
              </button>
            )}
          </div>
        </form>
      )}
      {!available.length && (
        <p className="field-help">
          Connect an input with declared object fields to select individual
          fields.
        </p>
      )}
      {(configured || mappings.length > 0) && (
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={disabled}
          onClick={() => save([])}
        >
          Use automatic mapping
        </button>
      )}
      {dirty && (
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={disabled}
          onClick={() => edit(saved)}
        >
          Discard mapping edits
        </button>
      )}
    </details>
  );
}
