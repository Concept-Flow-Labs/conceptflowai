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
  const saved = JSON.stringify(schema, null, 2);
  const [edit, setEdit] = useState<{ text: string; saved: string }>();
  const text = edit?.saved === saved ? edit.text : saved;
  const [error, setError] = useState<unknown>(null);
  return (
    <div>
      <SchemaEditor
        id="workflow-input-schema"
        label="Manual workflow input schema"
        text={text}
        disabled={disabled}
        objectOnly
        onChange={(text) => {
          try {
            const value: unknown = JSON.parse(text);
            if (!schemaValid(value) || value.type !== "object")
              throw new Error(
                "Workflow inputs require an explicit closed object schema.",
              );
            onApply(value);
            setEdit({ text, saved: JSON.stringify(value, null, 2) });
            onDirty(false);
            setError(null);
          } catch (failure) {
            setEdit({ text, saved });
            onDirty(true);
            setError(failure);
          }
        }}
      />
      <ErrorNotice error={error} />
      {!!error && (
        <button
          type="button"
          className="text-link"
          disabled={disabled}
          onClick={() => {
            setEdit(undefined);
            setError(null);
            onDirty(false);
          }}
        >
          Discard invalid edit
        </button>
      )}
    </div>
  );
}
