import { useState } from "react";
import type { WorkflowNode } from "./graph";
import { ErrorNotice } from "./ui";

export function AiNodeEditor({
  node,
  disabled,
  onSave,
  editDraft = false,
}: {
  node: WorkflowNode;
  disabled: boolean;
  editDraft?: boolean;
  onSave: (instructions: string) => void | Promise<void>;
}) {
  const original =
    typeof node.config.instructions === "string"
      ? node.config.instructions
      : "";
  const [instructions, setInstructions] = useState(original);
  const [error, setError] = useState<unknown>(null);

  if (editDraft)
    return (
      <label>
        Instructions
        <textarea
          rows={5}
          value={original}
          maxLength={4000}
          required
          disabled={disabled}
          onChange={(event) => void onSave(event.target.value)}
        />
      </label>
    );

  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        if (disabled || !instructions.trim()) return;
        setError(null);
        void Promise.resolve()
          .then(() => onSave(instructions.trim()))
          .catch(setError);
      }}
    >
      <label>
        Instructions
        <textarea
          rows={5}
          value={instructions}
          maxLength={4000}
          required
          disabled={disabled}
          onChange={(event) => setInstructions(event.target.value)}
        />
      </label>
      <p>
        The configured OpenAI model receives this step’s input and returns text.
      </p>
      <ErrorNotice error={error} />
      <button
        className="button button-secondary"
        type="submit"
        disabled={disabled || !instructions.trim()}
      >
        Save AI Node
      </button>
    </form>
  );
}
