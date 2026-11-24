import { useParams } from "react-router-dom";
import { FunctionWorkflowPage } from "./FunctionWorkflowPage";

export function WorkflowPage() {
  const { workflowId = "" } = useParams();
  return <FunctionWorkflowPage key={workflowId} workflowId={workflowId} />;
}
