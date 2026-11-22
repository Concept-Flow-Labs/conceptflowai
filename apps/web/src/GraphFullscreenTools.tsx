const tools = [
  ["palette", "Add steps"],
  ["steps", "Step list"],
  ["settings", "Settings"],
  ["draft", "Draft"],
  ["ai", "AI activity"],
] as const;

export type GraphTool = (typeof tools)[number][0];

export function GraphFullscreenTools({
  active,
  onToggle,
}: {
  active: GraphTool | null;
  onToggle: (tool: GraphTool) => void;
}) {
  return (
    <div
      className="graph-fullscreen-tools"
      role="group"
      aria-label="Canvas tools"
    >
      {tools.map(([tool, label]) => (
        <button
          key={tool}
          id={`graph-tool-${tool}`}
          type="button"
          className="button button-secondary"
          aria-controls={`graph-panel-${tool}`}
          aria-expanded={active === tool}
          onClick={(event) => {
            event.currentTarget.focus({ preventScroll: true });
            onToggle(tool);
          }}
        >
          {label}
        </button>
      ))}
    </div>
  );
}
