import { useState } from "react";
import { SchemaEditor } from "./FunctionFields";
import { schemaValid, type JsonSchema } from "./functionSchemas";
import { ErrorNotice } from "./ui";

export function WorkflowInputEditor({
  schema,
  disabled,
  onApply,
  onDirty,
}: {
  schema: JsonSchema;
  disabled: boolean;
  onApply: (value: JsonSchema) => void;
  onDirty: (value: boolean) => void;
}) {
  const [text, setText] = useState(JSON.stringify(schema, null, 2));
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<unknown>(null);
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        try {
          const value: unknown = JSON.parse(text);
          if (!schemaValid(value) || value.type !== "object")
            throw new Error(
              "Workflow inputs require an explicit closed object schema.",
            );
          onApply(value);
          setDirty(false);
          onDirty(false);
          setError(null);
        } catch (failure) {
          setError(failure);
        }
      }}
    >
      <SchemaEditor
        id="workflow-input-schema"
        label="Manual workflow input schema"
        text={text}
        disabled={disabled}
        objectOnly
        onChange={(value) => {
          setText(value);
          setDirty(true);
          onDirty(true);
          setError(null);
        }}
      />
      <button
        className="button button-small button-secondary"
        disabled={disabled || !dirty}
      >
        Apply workflow input schema
      </button>
      <ErrorNotice error={error} />
    </form>
  );
}
