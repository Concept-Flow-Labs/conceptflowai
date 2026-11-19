import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { createCompletionScope } from "./queryPolicy";

export function useCommandScope(workspaceId: string) {
  const location = useLocation();
  const [scope] = useState(createCompletionScope);
  useEffect(() => () => scope.invalidate(), [scope, workspaceId, location.key]);
  return scope.capture;
}
