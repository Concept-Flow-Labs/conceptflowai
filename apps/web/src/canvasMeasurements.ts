import type { DimensionChange, Dimensions } from "@xyflow/react";

export function retainCanvasMeasurements(
  previous: ReadonlyMap<string, Dimensions>,
  changes: readonly DimensionChange[],
  nodeIds: ReadonlySet<string>,
): ReadonlyMap<string, Dimensions> {
  const next = new Map([...previous].filter(([id]) => nodeIds.has(id)));
  for (const { id, dimensions } of changes) {
    if (
      !nodeIds.has(id) ||
      !dimensions ||
      !(dimensions.width > 0 && dimensions.height > 0)
    )
      continue;
    const measured = next.get(id);
    if (
      measured?.width !== dimensions.width ||
      measured.height !== dimensions.height
    )
      next.set(id, dimensions);
  }
  return next.size === previous.size &&
    [...next].every(([id, size]) => previous.get(id) === size)
    ? previous
    : next;
}
