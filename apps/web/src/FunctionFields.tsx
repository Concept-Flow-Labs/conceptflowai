import { useState } from "react";
import {
  isObject,
  parseJson,
  schemaValid,
  valueIssues,
  type JsonSchema,
  type FunctionIssue,
} from "./functionSchemas";

export function ValidationIssues({
  issues,
  count = issues.length,
}: {
  issues: FunctionIssue[];
  count?: number;
}) {
  return (
    <div aria-live="polite">
      {count > 0 && (
        <p>
          {count} validation issue{count === 1 ? "" : "s"}
        </p>
      )}
      <ul>
        {issues.map((issue, index) => (
          <li key={`${issue.path}:${issue.code}:${index}`}>
            <strong>{issue.path}</strong>
            {issue.line
              ? ` · line ${issue.line}${issue.column ? `, column ${issue.column}` : ""}`
              : ""}
            : {issue.message} <span className="muted">({issue.code})</span>
          </li>
        ))}
      </ul>
      {count > issues.length && (
        <p>
          The server returned {issues.length} of {count} issues. Correct these
          and validate again to review the remaining issues.
        </p>
      )}
    </div>
  );
}

const schemaTypes = [
  "object",
  "array",
  "string",
  "number",
  "integer",
  "boolean",
  "null",
];
function typeSchema(kind: string): JsonSchema {
  return kind === "object"
    ? { type: kind, properties: {}, required: [], additionalProperties: false }
    : kind === "array"
      ? { type: kind, items: { type: "string" } }
      : { type: kind };
}
export function SchemaEditor({
  id,
  label,
  text,
  onChange,
  disabled,
  objectOnly = false,
}: {
  id: string;
  label: string;
  text: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  objectOnly?: boolean;
}) {
  const [newName, setNewName] = useState("");
  const [newType, setNewType] = useState("string");
  let schema: JsonSchema | null = null;
  try {
    const value: unknown = JSON.parse(text);
    if (schemaValid(value)) schema = value;
  } catch {
    /* Keep invalid schema text repairable. */
  }
  const properties =
    schema?.type === "object" && isObject(schema.properties)
      ? schema.properties
      : {};
  function update(value: JsonSchema) {
    onChange(JSON.stringify(value, null, 2));
  }
  function field(name: string, kind: string, required = true) {
    if (!schema) return;
    update({
      ...schema,
      properties: { ...properties, [name]: typeSchema(kind) },
      required: required
        ? [
            ...new Set([
              ...(Array.isArray(schema.required) ? schema.required : []),
              name,
            ]),
          ]
        : (schema.required ?? []),
    });
  }
  const validName =
    !!newName.trim() &&
    newName.length <= 200 &&
    !Object.hasOwn(properties, newName);
  return (
    <div className="schema-editor">
      <h4>{label}</h4>
      {!objectOnly && (
        <label htmlFor={`${id}-type`}>
          Root value type
          <select
            id={`${id}-type`}
            disabled={disabled}
            value={schema ? String(schema.type) : ""}
            onChange={(event) => update(typeSchema(event.target.value))}
          >
            <option disabled value="">
              Repair the schema below
            </option>
            {schemaTypes.map((type) => (
              <option key={type} value={type}>
                {type}
              </option>
            ))}
          </select>
        </label>
      )}
      {schema?.type === "object" && (
        <>
          <p className="field-help">
            Declared fields become typed manual controls. Missing optional
            values stay distinct from empty text, zero, false and null.
          </p>
          {Object.entries(properties).map(([name, child], index) => (
            <div key={name}>
              <strong>{name}</strong>
              <label htmlFor={`${id}-field-${index}`}>
                Field type
                <select
                  id={`${id}-field-${index}`}
                  disabled={disabled}
                  value={isObject(child) ? String(child.type) : ""}
                  onChange={(event) =>
                    field(
                      name,
                      event.target.value,
                      Array.isArray(schema.required) &&
                        schema.required.includes(name),
                    )
                  }
                >
                  {schemaTypes.map((type) => (
                    <option key={type} value={type}>
                      {type}
                    </option>
                  ))}
                </select>
              </label>
              <div className="button-row">
                <label className="checkbox-label">
                  <input
                    type="checkbox"
                    disabled={disabled}
                    checked={
                      Array.isArray(schema.required) &&
                      schema.required.includes(name)
                    }
                    onChange={(event) =>
                      update({
                        ...schema,
                        required: event.target.checked
                          ? [
                              ...new Set([
                                ...(Array.isArray(schema.required)
                                  ? schema.required
                                  : []),
                                name,
                              ]),
                            ]
                          : (Array.isArray(schema.required)
                              ? schema.required
                              : []
                            ).filter((value) => value !== name),
                      })
                    }
                  />
                  Required {name}
                </label>
                <button
                  type="button"
                  className="button button-small button-secondary"
                  disabled={disabled}
                  onClick={() =>
                    update({
                      ...schema,
                      properties: Object.fromEntries(
                        Object.entries(properties).filter(
                          ([key]) => key !== name,
                        ),
                      ),
                      required: (Array.isArray(schema.required)
                        ? schema.required
                        : []
                      ).filter((value) => value !== name),
                    })
                  }
                >
                  Remove {name}
                </button>
              </div>
            </div>
          ))}
          <label htmlFor={`${id}-new-name`}>
            New field name
            <input
              id={`${id}-new-name`}
              value={newName}
              maxLength={200}
              disabled={disabled}
              onChange={(event) => setNewName(event.target.value)}
            />
          </label>
          <label htmlFor={`${id}-new-type`}>
            New field type
            <select
              id={`${id}-new-type`}
              value={newType}
              disabled={disabled}
              onChange={(event) => setNewType(event.target.value)}
            >
              {schemaTypes.map((type) => (
                <option key={type} value={type}>
                  {type}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="button button-small button-secondary"
            disabled={disabled || !validName}
            onClick={() => {
              field(newName, newType);
              setNewName("");
            }}
          >
            Add field
          </button>
        </>
      )}
      <details open={!schema || (objectOnly && schema.type !== "object")}>
        <summary>Advanced JSON Schema</summary>
        <label htmlFor={id}>{label} JSON</label>
        <textarea
          id={id}
          rows={7}
          className="mono"
          value={text}
          disabled={disabled}
          spellCheck={false}
          onChange={(event) => onChange(event.target.value)}
          aria-invalid={!schema || (objectOnly && schema.type !== "object")}
        />
        <p className="field-help">
          Add nested fields, array item types, enums, titles and bounds here.
          Remote references, executable expressions and implicit defaults are
          unavailable.
        </p>
      </details>
      {(!schema || (objectOnly && schema.type !== "object")) && (
        <p role="alert">
          Use a supported {objectOnly ? "object " : ""}schema. Objects must
          reject additional properties and arrays require an item schema.
        </p>
      )}
    </div>
  );
}

function ValueField({
  schema,
  value,
  onChange,
  id,
  label,
  disabled,
}: {
  schema: JsonSchema;
  value: unknown;
  onChange: (value: unknown) => void;
  id: string;
  label: string;
  disabled: boolean;
}) {
  const [raw, setRaw] = useState(() =>
    JSON.stringify(value ?? (schema.type === "array" ? [] : {}), null, 2),
  );
  const [error, setError] = useState("");
  if (Array.isArray(schema.enum))
    return (
      <label htmlFor={id}>
        {label}
        <select
          id={id}
          disabled={disabled}
          value={
            value === undefined
              ? ""
              : String(
                  schema.enum.findIndex(
                    (item) => JSON.stringify(item) === JSON.stringify(value),
                  ),
                )
          }
          onChange={(event) =>
            onChange(
              event.target.value === ""
                ? undefined
                : (schema.enum as unknown[])[Number(event.target.value)],
            )
          }
        >
          <option value="">Choose a value</option>
          {schema.enum.map((item, index) => (
            <option key={index} value={index}>
              {typeof item === "string" ? item : JSON.stringify(item)}
            </option>
          ))}
        </select>
      </label>
    );
  if (schema.type === "boolean")
    return (
      <label htmlFor={id}>
        {label}
        <select
          id={id}
          disabled={disabled}
          value={value === undefined ? "" : value ? "true" : "false"}
          onChange={(event) =>
            onChange(
              event.target.value === ""
                ? undefined
                : event.target.value === "true",
            )
          }
        >
          <option value="">Choose true or false</option>
          <option value="true">True</option>
          <option value="false">False</option>
        </select>
      </label>
    );
  if (schema.type === "null")
    return (
      <label className="checkbox-label">
        <input
          type="checkbox"
          disabled={disabled}
          checked={value === null}
          onChange={(event) =>
            onChange(event.target.checked ? null : undefined)
          }
        />
        {label}: explicit null
      </label>
    );
  if (schema.type === "object" || schema.type === "array")
    return (
      <div>
        <label htmlFor={id}>
          {label} (JSON {String(schema.type)})
        </label>
        <textarea
          id={id}
          rows={5}
          className="mono"
          value={raw}
          disabled={disabled}
          onChange={(event) => {
            setRaw(event.target.value);
            try {
              onChange(parseJson(event.target.value));
              setError("");
            } catch {
              onChange(event.target.value);
              setError(
                "Enter valid JSON. The run remains blocked until this value is valid.",
              );
            }
          }}
        />
        <button
          type="button"
          className="button button-small button-secondary"
          disabled={disabled}
          onClick={() => {
            try {
              onChange(parseJson(raw));
              setError("");
            } catch {
              onChange(raw);
              setError("Enter valid JSON before using this value.");
            }
          }}
        >
          Use JSON value
        </button>
        {error && <p role="alert">{error}</p>}
      </div>
    );
  return (
    <label htmlFor={id}>
      {label}
      <input
        id={id}
        disabled={disabled}
        type={schema.type === "string" ? "text" : "number"}
        step={schema.type === "integer" ? "1" : "any"}
        value={
          typeof value === "string" || typeof value === "number" ? value : ""
        }
        onChange={(event) =>
          onChange(
            schema.type === "string"
              ? event.target.value
              : event.target.value === ""
                ? undefined
                : Number(event.target.value),
          )
        }
      />
    </label>
  );
}

export function JsonInputForm({
  schema,
  value,
  onChange,
  disabled = false,
  id = "workflow-input",
}: {
  schema: JsonSchema;
  value: Record<string, unknown>;
  onChange: (value: Record<string, unknown>) => void;
  disabled?: boolean;
  id?: string;
}) {
  if (!schemaValid(schema) || schema.type !== "object")
    return (
      <p role="alert">
        This revision needs a valid object input schema before it can run.
      </p>
    );
  const properties = (schema.properties ?? {}) as Record<string, JsonSchema>;
  return (
    <fieldset disabled={disabled}>
      <legend>Workflow inputs</legend>
      {!Object.keys(properties).length && (
        <p className="field-help">This workflow takes an empty input object.</p>
      )}
      {Object.entries(properties).map(([name, child], index) => (
        <div key={`${id}:${name}:${JSON.stringify(child)}`}>
          <ValueField
            schema={child}
            value={value[name]}
            id={`${id}-${index}`}
            label={`${typeof child.title === "string" ? child.title : name}${Array.isArray(schema.required) && schema.required.includes(name) ? " (required)" : " (optional)"}`}
            disabled={disabled}
            onChange={(next) => {
              const result = { ...value };
              if (next === undefined) delete result[name];
              else
                Object.defineProperty(result, name, {
                  value: next,
                  enumerable: true,
                  writable: true,
                  configurable: true,
                });
              onChange(result);
            }}
          />
          {typeof child.description === "string" && (
            <p className="field-help">{child.description}</p>
          )}
          {Object.hasOwn(value, name) && (
            <button
              type="button"
              className="button button-small button-secondary"
              onClick={() => {
                const next = { ...value };
                delete next[name];
                onChange(next);
              }}
            >
              Clear {name}
            </button>
          )}
        </div>
      ))}
      <ValidationIssues issues={valueIssues(schema, value)} />
    </fieldset>
  );
}
