import type { WorkflowDefinition } from "@conceptflowai/workflow-schema";
import { tabularMediaType } from "./spreadsheets";
import type { components, paths } from "./generated/api";
import {
  fileInputName,
  graphIssues,
  orderedNodes,
  rawSourceColumns,
} from "./graph";

export type Session = components["schemas"]["SessionView"];
export type Workspace = components["schemas"]["WorkspaceView"];
export type Workflow = components["schemas"]["WorkflowView"];
export type Draft = components["schemas"]["DraftView"];
export type Revision = components["schemas"]["RevisionView"];
export type Artifact = components["schemas"]["ArtifactView"];
export type Upload = components["schemas"]["UploadView"];
export type Run = components["schemas"]["RunView"];
export type RunSummary = components["schemas"]["RunSummary"];
export type Capabilities = components["schemas"]["Capabilities"];
export type CreatedWorkflow = components["schemas"]["CreatedWorkflow"];
export type Step = components["schemas"]["StepView"];
export type StepDetail = components["schemas"]["StepDetailView"];
type ServerPatch = NonNullable<
  paths["/api/v1/workflows/{workflow_id}/draft"]["patch"]["requestBody"]
>["content"]["application/json"];
export type Patch = Omit<ServerPatch, "operations"> & {
  operations: (
    | ServerPatch["operations"][number]
    | { op: "set_connection_binding"; alias: string; connection_id: string }
    | { op: "remove_connection_binding"; alias: string }
  )[];
};

export interface Issue {
  code: string;
  message: string;
  path?: string;
  line?: number;
  column?: number;
}
export interface Validation {
  valid: boolean;
  publishable: boolean;
  issues: Issue[];
}
export interface Preview {
  source_format?: "csv" | "xlsx";
  sheet_name?: string;
  header_row?: number;
  columns: (string | { name: string })[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
}
export interface Versioned<T> {
  value: T;
  etag: string | null;
}

const fallbackMessages: Record<string, string> = {
  CONNECTOR_UNAVAILABLE:
    "Connector execution is unavailable. Ask the operator to check its broker and deployment configuration.",
  CONNECTOR_BROKER_UNAVAILABLE:
    "The connector broker is unavailable. Existing account scopes and action history remain available.",
  CONNECTOR_POLICY_UNAVAILABLE:
    "No current approved account policy is available. Refresh policies or contact the operator.",
  CONNECTOR_POLICY_CHANGED:
    "The account policy changed. Review a new grant before running this operation.",
  CONNECTOR_GRANT_UNAVAILABLE:
    "Choose an active, unexpired account grant for this operation.",
  CONNECTOR_SCOPE_CHANGED:
    "The account scope changed. Refresh and review its current permissions.",
  CONNECTOR_VERSION_CONFLICT:
    "This account or action changed in another session. Refresh and review it again.",
  CONNECTOR_REQUEST_CHANGED:
    "The prepared external request changed. Refresh and review its current exact arguments.",
  CONNECTOR_CREDENTIAL_UNAVAILABLE:
    "Account credentials are unavailable. Sign in again or ask the operator to configure them.",
  CONNECTOR_AUTH_FAILED:
    "The provider rejected this account's credentials. Sign in again or contact the operator.",
  CONNECTOR_RESOURCE_FORBIDDEN:
    "The account policy does not allow the selected resource. Choose an approved resource or request a policy change.",
  CONNECTOR_FIELD_FORBIDDEN:
    "The account policy does not allow one of the selected fields.",
  CONNECTOR_OUTPUT_SCHEMA_MISMATCH:
    "The provider result did not match this step's declared result schema. Review required fields, types and limits before another run.",
  CONNECTOR_DRIVER_UNAVAILABLE:
    "This database adapter needs its optional driver installed in the connector broker.",
  EXPORT_PRIVATE_CODE_UNSUPPORTED:
    "Custom function source stays private. Portable export, import and saved-draft duplication are unavailable for this workflow.",
  PLANNING_PRIVATE_CODE_CONTEXT_UNSUPPORTED:
    "Existing function source stays outside workflow-planning context. Generate source from the selected function's description and saved schemas in the builder.",
  PYTHON_SYNTAX_INVALID:
    "Correct the Python syntax at the reported line and column, then validate again.",
  PYTHON_SIGNATURE_INVALID:
    "Define main(**kwargs) for object fields or main(inputs) for the full JSON value.",
  SANDBOX_UNAVAILABLE:
    "The isolated runner is unavailable. Ask the operator to check its configured broker and image.",
  SANDBOX_POLICY_INVALID:
    "The isolated runner policy or image no longer matches this deployment. Ask the operator to review its configuration.",
  SANDBOX_TIMEOUT:
    "The function exceeded its execution time limit. Reduce the work or correct the function before a new test or run.",
  SANDBOX_OUTPUT_LIMIT:
    "The function returned too much JSON. Return a smaller result within the configured limit.",
  SANDBOX_OUTPUT_INVALID:
    "The function must return finite JSON matching the declared output schema. Large exact integers must be represented as strings.",
  SANDBOX_INPUT_INVALID:
    "Provide bounded JSON matching the declared input schema, using strings for large exact integers.",
  SANDBOX_EXECUTION_FAILED:
    "The isolated function could not complete. Review and test its source with the intended inputs.",
  SANDBOX_SOURCE_INVALID:
    "The function source could not be validated. Review its syntax and main function signature.",
  SANDBOX_CANCELLED:
    "The isolated function was cancelled. No further result will be accepted for that attempt.",
  SANDBOX_CLEANUP_UNCERTAIN:
    "The runner could not confirm cleanup. Ask the operator to review this attempt before starting more work.",
  JSON_TRIGGERS_DISABLED:
    "JSON triggers are disabled for this deployment. Manual runs remain separate.",
  JSON_TIMERS_DISABLED:
    "Timer admission is disabled. Ask the operator to enable its reviewed scheduler profile.",
  JSON_TRIGGER_CONFLICT:
    "This trigger changed. Refresh and review its current state before trying again.",
  JSON_TRIGGER_SCOPE_CHANGED:
    "The trigger authority changed. Review its exact pinned version, inputs and recurrence before activation.",
  JSON_TRIGGER_PINS_CHANGED:
    "This trigger's implementation pins are unavailable. Review and publish a supported version, then create a new binding.",
  JSON_TRIGGER_INPUT_INVALID:
    "Provide typed JSON inputs satisfying the trigger's pinned workflow schema.",
  JSON_TRIGGER_PROFILE_UNSUPPORTED:
    "JSON triggers require a supported Python function workflow. File-based reports use fresh-input schedules.",
  JSON_TRIGGER_CAPACITY:
    "The workspace or workflow has reached its run concurrency limit. Wait for active work to finish.",
  JSON_TRIGGER_UNAUTHORIZED:
    "The webhook token is unavailable or invalid. Review the trigger's private credential.",
  PYTHON_SANDBOX_UNAVAILABLE:
    "An operator must configure the isolated Python runner before testing or running functions. Draft authoring remains available.",
  PYTHON_SOURCE_UNAPPROVED:
    "Review and approve the exact source in the function inspector, apply its settings, and save the draft.",
  PYTHON_SOURCE_INVALID:
    "Review the function source and its reported line and column before publication.",
  PYTHON_PROFILE_UNSUPPORTED:
    "Use a separate linear workflow containing only Python functions.",
  PLANNING_PYTHON_CONTEXT_UNSUPPORTED:
    "Generate a function from the Action's requirements and connected schemas.",
  EXPORT_PYTHON_UNSUPPORTED:
    "Custom function source is private. Portable export and duplication are unavailable for this workflow.",
  JSON_TRIGGER_DISABLED:
    "JSON triggers are disabled for this deployment. Manual runs remain separate.",

  WORKFLOW_ARCHIVED:
    "This workflow is archived. Restore it before changing it or starting new work. Existing runs can continue.",
  ACTION_INPUT_UNAVAILABLE:
    "The original input could not be verified for this Action attempt.",
  WORKFLOW_LIFECYCLE_CONFLICT:
    "This workflow's archive state changed. Refresh it and review the current state before trying again.",
  WORKFLOW_LIFECYCLE_VERSION_REQUIRED:
    "Refresh this workflow to obtain its current archive or restore token.",
  WORKFLOW_LIFECYCLE_VERSION_INVALID:
    "Refresh this workflow and use its current archive or restore token.",
  WORKFLOW_DELETE_CONFLICT:
    "This workflow changed or is busy. Refresh the library and review it again before deleting.",
  WORKFLOW_DELETE_FORBIDDEN:
    "You do not have permission to delete this workflow.",
  WORKFLOW_DELETE_TOKEN_REQUIRED:
    "Refresh the library and review this workflow before deleting.",
  WORKFLOW_DELETE_TOKEN_INVALID:
    "Refresh the library and review this workflow before deleting.",
  TEMPLATE_NOT_FOUND:
    "This template version is unavailable. Refresh the template catalog and choose a listed version.",
  TEMPLATE_REVIEW_CHANGED:
    "Refresh the template catalog and review this version again before creating a draft.",
  TEMPLATE_CATALOG_UNAVAILABLE:
    "The template catalog could not be verified. Try again or ask the operator to check the installation.",
  IMPORT_PACKAGE_INVALID:
    "Choose a supported workflow export package. Malformed or ambiguous JSON cannot be imported.",
  IMPORT_PACKAGE_TOO_LARGE:
    "Choose a workflow export package no larger than 1 MiB.",
  IMPORT_HASH_INVALID:
    "The workflow package checksum does not match. Export the workflow again.",
  IMPORT_REVIEW_CHANGED:
    "Review this captured package again before importing it as a draft.",
  SOURCE_POLL_INTERVAL_INVALID:
    "Choose a whole polling interval from 5 to 1,440 minutes, or keep manual imports only.",
  SOURCE_POLL_INTERVAL_UNAFFORDABLE:
    "This polling interval exceeds the current request allowance. Use the server's minimum affordable interval or choose manual imports.",
  SOURCE_POLL_OVERLAP:
    "An import for this grant was already active. This polling occurrence was skipped without creating another import.",
  SOURCE_WORKSPACE_CAPACITY:
    "The workspace import capacity was full. This polling occurrence was skipped.",
  SOURCE_POLL_ATTENTION:
    "Polling is paused for review. Inspect the import outcome and explicitly activate the current exact grant scope before resuming.",
  SOURCE_POLL_TIME_INVALID:
    "The current polling clock or interval is unavailable. Refresh the grant and review its configured cadence.",
  NOTIFICATION_KEYS_INVALID:
    "Select distinct current notices from this inbox before saving their read status.",
  NOTIFICATION_NOT_FOUND:
    "This notice is no longer available in your current inbox. Refresh its latest state.",
  SOURCE_GRANT_EXPIRED:
    "This source grant expired. Prepare and review a new grant before further imports.",
  CONNECTIONS_DISABLED:
    "Source imports are disabled. Existing history, pause, revoke and active-import cancellation remain available.",
  CONNECTION_NOT_FOUND:
    "This source grant or import is unavailable to your account.",
  CONNECTION_FORBIDDEN:
    "A current workspace owner, admin or builder role is required to manage source grants.",
  CONNECTION_QUOTA:
    "The source-request or active-import allowance has been reached. Review existing jobs and limits before starting another import.",
  CONNECTION_STATE_CONFLICT:
    "The source grant or import changed. Refresh its current state and review the action again.",
  CONNECTION_INPUT_INVALID:
    "Review the approved source policy, collection, read start and grant lifetime.",
  CONNECTION_POLICY_CHANGED:
    "The operator account policy or credential version changed. Prepare a new reviewed grant for the current configuration.",
  SOURCE_AUTHORIZATION_REVOKED:
    "The current source grant no longer authorizes this work. Review its permissions, policy, expiry and revocation state.",
  SOURCE_AUTHORIZATION_UNAVAILABLE:
    "Current source authorization could not be verified. Refresh the grant before requesting more work.",
  SOURCE_LEASE_EXPIRED:
    "The bounded source read authority expired. Review recorded files before an explicit retry.",
  SOURCE_IMPORT_CANCELLED:
    "This import was cancelled. Already stored files or enrolled inputs may remain.",
  SOURCE_CANCELLED:
    "Source work stopped after cancellation or its deadline. Review the recorded import outcome.",
  SOURCE_UIDVALIDITY_CHANGED:
    "The mailbox identity changed. Review a new source grant before further reads.",
  SOURCE_AUTH_FAILED:
    "The source provider rejected its server-held credentials. Ask the operator to refresh account access, then prepare a new reviewed grant.",
  SOURCE_UNAVAILABLE:
    "The approved source server is temporarily unavailable. Review recorded files before explicitly retrying.",
  SOURCE_CHANGED:
    "The mailbox identity changed. Prepare a new reviewed grant before further imports.",
  SOURCE_FOLDER_UNAVAILABLE:
    "The approved mailbox folder is unavailable. Ask the operator to review the source policy.",
  SOURCE_REQUEST_QUOTA_EXCEEDED:
    "The daily source-request allowance is exhausted. Already charged requests remain accounted; wait for the UTC window to reset.",
  SOURCE_COLLECTION_CAPACITY:
    "The destination collection has reached its input capacity. Review its pending assignments before another import.",
  SOURCE_STORAGE_UNCERTAIN:
    "A private upload outcome is uncertain. Review its recorded files before explicitly retrying; no blind source replay is scheduled.",
  SOURCE_ATTEMPT_SPENT:
    "This source read was already attempted. Review its receipt and import outcome before a new explicit job.",
  SOURCE_TIMEOUT:
    "The bounded source read timed out. Review existing receipts before an explicit linked retry.",
  SOURCE_TLS_INVALID:
    "The approved source could not establish verified TLS. Ask the operator to correct its connection policy.",
  SOURCE_IMPORT_EXPIRED:
    "The import deadline expired. Already downloaded files or enrolled inputs may remain; review them before retrying.",
  SOURCE_NO_SUPPORTED_ATTACHMENTS:
    "This message has no supported CSV/XLSX attachment to enroll.",
  WORKSPACE_OWNER_REQUIRED:
    "Only the workspace owner can review or request deletion.",
  WORKSPACE_DELETION_DISABLED:
    "Workspace deletion requests require operator setup. Owner preview and retained status remain available.",
  DELETION_PLAN_CHANGED:
    "The workspace changed since this plan was reviewed. Refresh the plan and confirm the current scope again.",
  DELETION_REQUEST_INVALID:
    "Review the current workspace deletion plan and its explicit confirmation before retrying.",
  WORKSPACE_DELETING:
    "This workspace is fenced for deletion. Open its retained deletion status; future content work is unavailable.",
  SCHEDULES_DISABLED:
    "File-based schedules are disabled for this deployment. Existing history, pause controls and eligible input release remain available.",
  SCHEDULE_NOT_FOUND:
    "This schedule or input collection is unavailable to your account.",
  SCHEDULE_FORBIDDEN:
    "A current workspace owner, admin or builder role is required.",
  SCHEDULE_QUOTA: "The configured input or schedule capacity has been reached.",
  SCHEDULE_STATE_CONFLICT:
    "This schedule, collection or input assignment changed. Refresh its current state and review the action again.",
  SCHEDULE_NO_INPUT:
    "No eligible new file was available. This occurrence was skipped without creating a run.",
  SCHEDULE_OVERLAP:
    "A previous workflow run was still active. This overlapping occurrence was skipped.",
  SCHEDULE_MISFIRE:
    "Missed occurrences outside the allowed grace window were skipped.",
  SCHEDULE_AUTHORITY_CHANGED:
    "The pinned workflow authority or installed implementation changed. Review the current version and scope before activation.",
  SCHEDULE_AUTHORITY_REVOKED:
    "The schedule no longer has the required authority. Review its workflow, collection and permissions.",
  SCHEDULE_AUTHORITY_UNAVAILABLE:
    "The pinned workflow cannot currently be executed. Review its installed implementations before activation.",
  SCHEDULE_SELECTION_MISMATCH:
    "The published worksheet or header does not match the collection policy.",
  SCHEDULE_SOURCE_MISMATCH:
    "Choose a collection whose format matches the published workflow's file source.",
  SCHEDULE_SOURCE_UNSUPPORTED:
    "This published workflow does not use the supported single fresh-file input. Choose a compatible workflow version.",
  SCHEDULE_RECURRENCE_INVALID:
    "Review the recurrence, explicit IANA timezone and local time, then calculate a new preview.",
  SCHEDULE_HORIZON_EXCEEDED:
    "No requested occurrence fits within the supported schedule horizon. Choose an earlier anchor or recurrence.",
  SCHEDULE_TIME_INVALID:
    "Use an explicit valid UTC anchor and an available IANA timezone.",
  SCHEDULE_CURSOR_INVALID:
    "The history cursor is no longer available. Refresh the history from its first page.",
  COLLECTION_PAUSED:
    "The input collection is paused. Resume it and review the schedule separately before activation.",
  COLLECTION_COLUMNS_INCOMPATIBLE:
    "The collection policy does not guarantee every required source column. Choose a compatible collection.",
  COLLECTION_SIZE_LIMIT_INVALID:
    "Choose a collection file-size bound within the deployment upload limit.",
  INPUT_ARTIFACT_UNAVAILABLE:
    "Choose a ready, unexpired private source file matching the collection's format and size policy.",
  INPUT_COLUMNS_MISMATCH:
    "The validated source file is missing required collection columns.",
  INPUT_RECEIPT_CHANGED:
    "The file receipt no longer matches this validated input. Upload a fresh copy and review the old assignment.",
  XLSX_SHEET_REQUIRED: "Select a worksheet before choosing its header row.",
  XLSX_SHEET_UNAVAILABLE:
    "The named worksheet is unavailable in this workbook. Choose an available worksheet.",
  XLSX_SHEET_NOT_FOUND:
    "The named worksheet is unavailable in this workbook. Choose an available worksheet.",
  XLSX_SHEET_UNSUPPORTED:
    "This worksheet cannot be used. Choose an eligible worksheet or upload a corrected workbook.",
  XLSX_HEADER_ROW_INVALID:
    "Choose a whole physical header row number from 1 to 20.",
  XLSX_HEADER_INVALID:
    "Choose a header row with distinct, nonempty column names.",
  XLSX_HEADER_PREVIEW_UNAVAILABLE:
    "The selected header is unavailable in the bounded workbook preview. Choose an available header row or upload a smaller source workbook.",
  XLSX_HEADER_ROW_UNAVAILABLE:
    "The selected header is unavailable in the bounded workbook preview. Choose an available header row or upload a smaller source workbook.",
  XLSX_MERGED_CELLS_UNSUPPORTED:
    "Choose a worksheet and header with no merged cells in its header or data section.",
  XLSX_FORMULA_UNSUPPORTED:
    "Formula cells are not supported. Upload a workbook containing reviewed plain values.",
  XLSX_ROW_WIDTH_INVALID:
    "Some worksheet data extends beyond the selected header. Choose a complete header row or correct the workbook.",
  DELIVERY_DISABLED:
    "Live report email is disabled for this deployment. Ask the operator to enable a verified sender.",
  DELIVERY_NOT_CONFIGURED:
    "An email provider and verified sender must be configured by the operator before a report notice can be submitted.",
  DELIVERY_RECIPIENT_UNVERIFIED:
    "Verify your account email address before preparing a report notice.",
  DELIVERY_SENDER_UNVERIFIED:
    "The configured sender must be verified before report delivery is available.",
  DELIVERY_PROVIDER_UNAVAILABLE:
    "The selected sender is unavailable. Review the current provider setup.",
  DELIVERY_NOT_FOUND:
    "This delivery or private report is unavailable to your account.",
  DELIVERY_PERMISSION_REQUIRED:
    "Your workspace role cannot authorize report delivery.",
  DELIVERY_QUOTA_EXCEEDED:
    "The delivery allowance has been reached. Review the configured limits before trying again.",
  DELIVERY_LIMIT_INVALID:
    "Choose delivery limits within the deployment allowance.",
  DELIVERY_STATE_CONFLICT:
    "This delivery or authorization changed. Refresh and review the current state before acting.",
  DELIVERY_AUTHORIZATION_EXPIRED:
    "This delivery authorization is no longer valid. No new submission is authorized.",
  DELIVERY_ATTEMPTS_EXHAUSTED:
    "This request reached its allowed submission attempts.",
  APPROVAL_EXPIRED: "The approval expired before a submission was authorized.",
  APPROVAL_DENIED: "This report notice was denied.",
  RECONCILIATION_UNAVAILABLE:
    "No verified provider lookup is available. Check the provider dashboard; the application will not resend an uncertain message.",
  EFFECT_OUTCOME_UNKNOWN:
    "The provider may have accepted this message. Reconcile the outcome or check provider records before considering another request.",
  PLANNING_NOT_FOUND:
    "This planning request is unavailable or belongs to another account.",
  PLANNING_DISABLED: "AI planning is not configured for this deployment.",
  PLANNING_PROVIDER_UNAVAILABLE:
    "The selected model provider is currently unavailable. Try again later.",
  PLANNING_BUDGET_EXCEEDED:
    "The workspace planning allowance has been reached. Review the configured budget before starting another request.",
  PLANNING_DRAFT_CONFLICT:
    "The saved draft changed while this proposal was prepared. Start a request against the latest draft.",
  PLANNING_STATE_CONFLICT:
    "The planning request changed. Refresh its status before continuing.",
  PLANNING_CONSENT_REQUIRED:
    "Review and allow the selected context processing before continuing.",
  PLANNING_EXTERNAL_PROCESSING_DISABLED:
    "External model processing is disabled for this workspace. Choose an available local provider.",
  PLANNING_CONTEXT_UNAVAILABLE:
    "Choose a saved workflow and validated CSV from your workspace.",
  PLANNING_CONTEXT_TOO_LARGE:
    "The selected draft and column context is too large. Reduce the context before trying again.",
  PLANNING_CONTEXT_CHANGED:
    "The planning worker could not verify this request. Start a new request from the current draft. If it fails again, restart the local app or planning worker.",
  ACTION_SCHEMA_INCOMPATIBLE:
    "AI could not match the connected steps. Check what each connection passes, then generate again.",
  ACTION_PROPOSAL_REQUIRED:
    "AI did not return a function. Try generating again with a brief description of what this Action should do.",
  PYTHON_REVIEW_INVALID:
    "The reviewed code did not pass Python syntax or function signature checks. Edit the code and try again.",
  PYTHON_REVIEW_PROPOSAL_REQUIRED:
    "AI could not complete the code review. Review the code and try again.",
  PLANNING_POLICY_CHANGED:
    "The model configuration changed. Start a new planning request with the current configuration.",
  PLANNING_RESULT_CONFLICT:
    "The reviewed result changed. Refresh this request or prepare a fresh proposal.",
  PLANNING_CAPABILITY_CHANGED:
    "The installed workflow steps changed. Prepare a new proposal against the current configuration.",
  PLANNING_FILTER_CONTEXT_UNSUPPORTED:
    "AI planning is unavailable for workflows with private filter values. Edit the filter in the graphical builder.",
  PLANNING_FILTER_LITERAL_UNCONFIRMED:
    "State the exact filter comparison values in your request or clarification answers before preparing a new proposal.",
  EXPORT_FILTER_UNSUPPORTED:
    "Export and settings duplication are unavailable for filtered workflows until private filter values can be represented safely.",
  PLANNING_ANSWERS_INVALID:
    "Answer the displayed questions using the allowed choices.",
  PLANNING_OUTPUT_INVALID:
    "The model response could not be validated. Your saved workflow has not been changed.",
  PLANNING_PROPOSAL_INVALID:
    "The proposed changes did not pass workflow validation. Your saved workflow has not been changed.",
  PLANNING_RESULT_EXPIRED:
    "This proposal has expired. Prepare a new request for the current workflow.",
  AUTH_FAILED:
    "The configured model provider rejected its credentials. Ask the operator to update the provider configuration.",
  RATE_LIMITED:
    "The model provider reached its request limit. Wait before starting a fresh request.",
  TIMEOUT:
    "The model provider did not finish in time. You can start a fresh planning request.",
  PROVIDER_UNAVAILABLE:
    "The model provider is temporarily unavailable. Try a fresh request later.",
  RUN_NOT_FOUND: "This run is unavailable or belongs to another account.",
  WORKFLOW_NOT_FOUND: "This workflow is unavailable in your workspace.",
  UNSUPPORTED_NODE_VERSION:
    "This step version is not registered. Reload available steps and review the draft.",
  AUTHENTICATION_REQUIRED: "Your session has ended. Sign in to continue.",
  DRAFT_CONFLICT:
    "This workflow changed in another session. Reload the saved draft before editing again.",
  RUN_STATE_CONFLICT: "The run changed. Refresh its status and try again.",
  RUN_RESUME_PROFILE_UNSUPPORTED:
    "Recovery is available for failed JSON workflows.",
  RUN_RESUME_CHECKPOINT_UNAVAILABLE:
    "This run has no complete checkpoint for continuing from a failed step.",
  RUN_RESUME_WRITE_REQUIRES_REVIEW:
    "Check the connector write and its recorded outcome in the source run before starting new work.",
  WORKFLOW_NOT_PUBLISHABLE:
    "Resolve the highlighted workflow settings before publishing.",
  ARTIFACT_NOT_READY:
    "The file is still being validated. Its preview will appear when it is ready.",
  INPUT_EXPIRED: "This file has expired. Upload a fresh copy to continue.",
  ARTIFACT_UNAVAILABLE: "Choose a validated file from this workspace.",
  DEPENDENCY_UNAVAILABLE:
    "A service is temporarily unavailable. Try again in a moment.",
  QUOTA_EXCEEDED:
    "The workspace has reached its active run limit. Wait for a run to finish.",
  NODE_IMPLEMENTATION_UNAVAILABLE:
    "The workflow worker is unavailable in this deployment.",
  DECIMAL_VALUE_INVALID:
    "A selected cell contains an invalid decimal. Use plain decimal values without currency symbols or separators.",
  DECIMAL_VALUE_LIMIT_EXCEEDED:
    "A selected numeric value exceeds the supported decimal precision. Review the source values.",
  FILTER_CONFIG_INVALID:
    "Review the filter mode, exact column names, comparison types and values.",
  FILTER_COLUMN_MISSING:
    "A filter column is missing from the source table. Check the exact column name.",
  FILTER_COLUMN_TYPE_INVALID:
    "The filter comparison type is incompatible with the selected column.",
  FILTER_WORK_LIMIT_EXCEEDED:
    "The filter exceeds the supported input and condition limits.",
  FILTER_PROVENANCE_INVALID:
    "The filter could not verify its source data. Review the source and workflow before starting a new run.",
  FILTER_OUTPUT_INVALID:
    "The filter result did not match its verified input. Review the workflow before running again.",
  METRIC_VALUE_MISSING:
    "A required metric cell is empty. Correct the CSV and upload it again.",
  CSV_REQUIRED_COLUMN_MISSING:
    "The file is missing one or more required columns.",
  MIXED_CURRENCIES: "Group by currency to keep different currencies separate.",
  CSV_ROW_LIMIT_EXCEEDED: "The source file exceeds this workflow's row limit.",
  CSV_EMPTY: "The source file has no data rows. Add data and upload it again.",
  CURRENCY_VALUE_INVALID: "Use three uppercase letters for each currency code.",
  DECIMAL_AVERAGE_INEXACT:
    "This average has no supported exact finite decimal result. Choose another calculation.",
  RESULT_FILE_INVALID:
    "Return a filename and either text content or valid content_base64. Use a simple filename without directories.",
  PDF_RESULT_TOO_LONG:
    "This result exceeds the 200-page PDF limit. Download the full JSON result instead.",
  RUN_RESULT_UNAVAILABLE: "This run has no completed result to download.",
  REPORT_COLUMN_LIMIT_EXCEEDED:
    "The report has too many columns for the selected PDF template.",
  TABLE_EMPTY:
    "The table entering the calculation has no rows. Review the source and any filter conditions.",
  AGGREGATE_COLUMN_INVALID:
    "A grouping or metric column is missing from the preceding table. Review the step settings.",
  GROUP_VALUE_INVALID:
    "A grouping cell is empty or invalid. Correct the CSV and upload it again.",
  PDF_COLUMNS_INVALID:
    "The PDF template supports at most 12 grouping and metric columns with unique names.",
  PDF_METADATA_INVALID:
    "The report could not verify its source and row selection details. Review the workflow before running again.",
  PDF_LAYOUT_LIMIT_EXCEEDED:
    "The result does not fit within the PDF template's supported layout. Reduce the number or length of columns.",
  PDF_TEXT_UNSUPPORTED:
    "The report contains characters unsupported by the installed font.",
  OUTPUT_ROW_LIMIT_EXCEEDED:
    "The calculation produced more grouped rows than its configured limit.",
  OUTPUT_LIMIT_EXCEEDED:
    "The complete result exceeds the supported output size. Narrow the calculation and try again.",
  CONDITION_VALUE_MISSING:
    "The condition could not find a required field. Check the selected field and input.",
  CONDITION_TYPE_MISMATCH:
    "The condition received incompatible values. Check the comparison type.",
  CONDITION_NUMBER_INVALID:
    "Use finite numbers within the supported range in a condition.",
};

export function failureMessage(code: string): string {
  return Object.hasOwn(fallbackMessages, code)
    ? fallbackMessages[code]
    : "The request could not be completed. Review the details and try again.";
}
export interface FilterCounts {
  input: number;
  matched: number;
  excluded: number;
}
export function filterCounts(value: unknown): FilterCounts | null {
  if (!isObject(value)) return null;
  if (
    !["input_row_count", "matched_row_count", "excluded_row_count"].every(
      (key) => Object.hasOwn(value, key),
    )
  )
    return null;
  const counts = [
    value.input_row_count,
    value.matched_row_count,
    value.excluded_row_count,
  ];
  if (
    counts.some(
      (count) =>
        typeof count !== "number" ||
        !Number.isSafeInteger(count) ||
        count < 0 ||
        count > 10000,
    )
  )
    return null;
  const [input, matched, excluded] = counts as number[];
  return input === matched + excluded ? { input, matched, excluded } : null;
}
export function filterFailureMessage(
  code: string,
  counts: FilterCounts | null,
): string {
  if (code === "TABLE_EMPTY" && counts?.matched === 0)
    return counts.input > 0
      ? "No rows matched the filter. Review the conditions or choose another source file."
      : "The selected source has no data rows. Add data and start a new run.";
  return failureMessage(code);
}
export function errorLocation(
  details: Record<string, number> | null | undefined,
): string {
  return (["row", "column"] as const)
    .flatMap((key) => {
      const value = details?.[key];
      return typeof value === "number" &&
        Number.isSafeInteger(value) &&
        value > 0
        ? [`${key === "row" ? "Table row" : "column"} ${value}`]
        : [];
    })
    .join(", ");
}
export function reportMetricStep(
  definition: WorkflowDefinition | undefined,
  steps: Step[] | undefined,
): Step | undefined {
  if (!definition || !steps) return undefined;
  const result = definition.outputs.report;
  const output =
    result?.source === "node"
      ? definition.nodes.find((node) => node.id === result.node_id)
      : undefined;
  const artifact =
    output?.type === "artifact.output" ? output.inputs.artifact_id : undefined;
  const pdf =
    output?.type === "report.render_pdf"
      ? output
      : artifact?.source === "node"
        ? definition.nodes.find(
            (node) =>
              node.id === artifact.node_id && node.type === "report.render_pdf",
          )
        : undefined;
  const metrics = pdf?.inputs.metrics;
  const producer =
    metrics?.source === "node"
      ? metrics.node_id
      : [...orderedNodes(definition)]
          .reverse()
          .find((node) => node.type === "table.aggregate")?.id;
  return steps.find(
    (step) => step.node_id === producer && step.state === "SUCCEEDED",
  );
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    public issues: Issue[] = [],
  ) {
    super(failureMessage(code));
    this.name = "ApiError";
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function readIssues(value: unknown): Issue[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((issue): Issue[] => {
    if (!isObject(issue) || typeof issue.code !== "string") return [];
    return [
      {
        code: issue.code,
        message:
          typeof issue.message === "string"
            ? issue.message
            : "Review this setting.",
        path: typeof issue.path === "string" ? issue.path : undefined,
        line:
          typeof issue.line === "number" &&
          Number.isSafeInteger(issue.line) &&
          issue.line > 0
            ? issue.line
            : undefined,
        column:
          typeof issue.column === "number" &&
          Number.isSafeInteger(issue.column) &&
          issue.column > 0
            ? issue.column
            : undefined,
      },
    ];
  });
}

export async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<Versioned<T>> {
  if (!path.startsWith("/api/v1/"))
    throw new Error("API requests require a local application route.");
  let response: Response;
  try {
    response = await fetch(path, {
      ...options,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "DEPENDENCY_UNAVAILABLE");
  }
  if (response.status === 204)
    return { value: undefined as T, etag: response.headers.get("ETag") };
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiError(response.status, "DEPENDENCY_UNAVAILABLE");
  }
  if (!response.ok) {
    const error = isObject(body) && isObject(body.error) ? body.error : {};
    throw new ApiError(
      response.status,
      typeof error.code === "string" ? error.code : "REQUEST_FAILED",
      readIssues(error.issues),
    );
  }
  return { value: body as T, etag: response.headers.get("ETag") };
}

export function mutationHeaders(
  csrf: string,
  token?: string,
  key?: string,
): Headers {
  const headers = new Headers({
    "Content-Type": "application/json",
    "X-CSRF-Token": csrf,
  });
  if (token) headers.set("If-Match", token);
  if (key) headers.set("Idempotency-Key", key);
  return headers;
}

export async function mutate<T>(
  path: string,
  csrf: string,
  payload?: unknown,
  options: {
    method?: "POST" | "PATCH" | "DELETE";
    token?: string;
    key?: string;
  } = {},
): Promise<Versioned<T>> {
  return request<T>(path, {
    method: options.method ?? "POST",
    headers: mutationHeaders(csrf, options.token, options.key),
    ...(payload === undefined ? {} : { body: JSON.stringify(payload) }),
  });
}

export async function sha256(file: Blob): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    await file.arrayBuffer(),
  );
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

export function uploadHeaders(headers: Record<string, string>): Headers {
  // Browsers derive Content-Length from the exact Blob bytes. Setting this
  // forbidden header directly would prevent the signed request from working.
  return new Headers(
    Object.entries(headers).filter(
      ([key]) => key.toLowerCase() !== "content-length",
    ),
  );
}

export function validateFile(
  file: Pick<File, "name" | "size">,
  maximum: number,
): string | null {
  if (!tabularMediaType(file.name)) return "Choose a CSV or XLSX file.";
  if (file.size <= 0) return "The file is empty.";
  if (file.size > maximum)
    return `Choose a file smaller than ${Math.round(maximum / 1024 / 1024)} MiB.`;
  return null;
}

/** Shared signed-upload path; browser credentials never accompany storage PUTs. */
export async function uploadTabular(
  file: File,
  workspaceId: string,
  csrf: string,
  digest: string,
  idempotencyKey: string,
): Promise<Artifact> {
  const mediaType = tabularMediaType(file.name);
  if (!mediaType) throw new Error("Choose a CSV or XLSX file.");
  const reservation = (
    await mutate<Upload>(
      "/api/v1/artifacts/uploads",
      csrf,
      {
        workspace_id: workspaceId,
        file_name: file.name,
        media_type: mediaType,
        size_bytes: file.size,
        sha256: digest,
      },
      { key: idempotencyKey },
    )
  ).value;
  if (!reservation.upload_url && reservation.artifact.state !== "UPLOADING")
    return reservation.artifact;
  if (!reservation.upload_url)
    throw new Error("The upload reservation expired. Choose the file again.");
  const sent = await fetch(reservation.upload_url, {
    method: "PUT",
    headers: uploadHeaders(reservation.upload_headers),
    body: file,
    credentials: "omit",
    referrerPolicy: "no-referrer",
  });
  if (!sent.ok)
    throw new Error(
      "The file could not be uploaded. Check the connection and try again.",
    );
  return (
    await mutate<Artifact>(
      `/api/v1/artifacts/${reservation.artifact.id}/complete`,
      csrf,
    )
  ).value;
}
export const uploadCsv = uploadTabular;

export function draftPatch(
  name: string,
  groups: string[],
  maxRows: number,
  definition: WorkflowDefinition,
  source?: {
    sourceFormat: "csv" | "xlsx";
    sheetName: string;
    headerRow: number;
    groupingMode?: "groups" | "whole_file";
    upgradeAggregation?: boolean;
  },
): Patch {
  const ordered = orderedNodes(definition);
  const parser = ordered.find((node) =>
    ["file.read_csv", "file.read_xlsx"].includes(node.type),
  );
  const aggregate = ordered.find((node) => node.type === "table.aggregate");
  if (!parser || !aggregate)
    throw new Error(
      "This workflow does not use the supported report template.",
    );
  if (
    !name.trim() ||
    !Number.isInteger(maxRows) ||
    maxRows < 1 ||
    maxRows > 10000
  )
    throw new Error(
      "Provide a workflow name and a row limit from 1 to 10,000.",
    );
  const upgradeAggregation =
    source?.upgradeAggregation === true && aggregate.type_version === "1.0.0";
  if (
    !groups.length &&
    (source?.groupingMode === "groups" ||
      (aggregate.type_version !== "1.1.0" && !upgradeAggregation))
  )
    throw new Error(
      "Choose grouping columns, or explicitly enable whole-file totals for this draft.",
    );
  const config = {
    max_rows: maxRows,
    ...(source?.sourceFormat === "xlsx"
      ? { sheet_name: source.sheetName, header_row: source.headerRow }
      : {}),
  };
  if (
    source?.sourceFormat === "xlsx" &&
    (!source.sheetName ||
      Array.from(source.sheetName).length > 31 ||
      !Number.isInteger(source.headerRow) ||
      source.headerRow < 1 ||
      source.headerRow > 20)
  )
    throw new Error(
      "Select an exact worksheet name and a header row from 1 to 20.",
    );
  const sourceType =
    source?.sourceFormat === "xlsx"
      ? "file.read_xlsx"
      : source
        ? "file.read_csv"
        : parser.type;
  const sourceOperations: Patch["operations"] =
    sourceType === parser.type
      ? [{ op: "update_node_config", node_id: parser.id, changes: config }]
      : [
          { op: "remove_node", node_id: parser.id },
          {
            op: "add_node",
            node: {
              ...parser,
              type: sourceType,
              config: {
                required_columns: parser.config.required_columns ?? [],
                ...config,
              },
            },
          },
          ...definition.edges
            .filter((edge) => edge.from === parser.id || edge.to === parser.id)
            .map((edge) => ({
              op: "connect_control" as const,
              from_node_id: edge.from,
              port: edge.port,
              to_node_id: edge.to,
            })),
        ];
  return {
    operations: [
      { op: "set_metadata", name: name.trim() },
      ...sourceOperations,
      ...(upgradeAggregation
        ? [
            {
              op: "set_node_version" as const,
              node_id: aggregate.id,
              type_version: "1.1.0",
            },
          ]
        : []),
      {
        op: "update_node_config",
        node_id: aggregate.id,
        changes: { group_by: groups },
      },
    ],
  };
}

export function reportInputReadiness(
  preview: Preview | undefined,
  definition: WorkflowDefinition | undefined,
) {
  const templateReady = reportEditorReady(definition);
  const inputName =
    definition && templateReady ? fileInputName(definition.input_schema) : null;
  const ordered = definition ? orderedNodes(definition) : [];
  const parser = ordered.find((node) =>
    ["file.read_csv", "file.read_xlsx"].includes(node.type),
  );
  const requiredColumns = definition ? rawSourceColumns(definition) : [];
  const columns =
    preview?.columns.map((column) =>
      typeof column === "string" ? column : column.name,
    ) ?? [];
  const missingColumns = preview
    ? requiredColumns.filter((name) => !columns.includes(name))
    : [];
  const maxRows =
    typeof parser?.config.max_rows === "number"
      ? parser.config.max_rows
      : 10000;
  const rowLimitExceeded = !!preview && preview.row_count > maxRows;
  const columnLimitExceeded =
    !!definition?.nodes.some((node) => node.type === "table.filter") &&
    requiredColumns.length > 100;
  const sourceMatches =
    !!preview &&
    (parser?.type === "file.read_xlsx"
      ? preview.source_format === "xlsx" &&
        preview.sheet_name === parser.config.sheet_name &&
        preview.header_row === parser.config.header_row
      : preview.source_format !== "xlsx");
  return {
    templateReady,
    inputName,
    requiredColumns,
    missingColumns,
    maxRows,
    rowLimitExceeded,
    columnLimitExceeded,
    sourceMatches,
    ready:
      templateReady &&
      !!preview &&
      sourceMatches &&
      missingColumns.length === 0 &&
      !columnLimitExceeded &&
      !rowLimitExceeded,
  };
}

/** UI shape support only; publication and runs also require server validation. */
export function reportEditorReady(
  definition: WorkflowDefinition | undefined,
): boolean {
  if (!definition || graphIssues(definition).length) return false;
  const schema = definition.input_schema;
  const properties = schema.properties;
  const inputName = fileInputName(schema);
  const field = isObject(properties) ? properties[inputName] : null;
  const supportedSchema = (value: Record<string, unknown>, keys: string[]) =>
    Object.keys(value).every((key) => keys.includes(key)) &&
    ["title", "description"].every(
      (key) => !(key in value) || typeof value[key] === "string",
    );
  if (
    !supportedSchema(schema, [
      "type",
      "properties",
      "required",
      "additionalProperties",
      "title",
      "description",
    ]) ||
    !isObject(properties) ||
    Object.keys(properties).length !== 1 ||
    !isObject(field) ||
    !supportedSchema(field, [
      "type",
      "minLength",
      "maxLength",
      "title",
      "description",
    ]) ||
    field.type !== "string" ||
    ("minLength" in field &&
      (typeof field.minLength !== "number" ||
        !Number.isSafeInteger(field.minLength) ||
        field.minLength < 0 ||
        field.minLength > 36)) ||
    ("maxLength" in field &&
      (typeof field.maxLength !== "number" ||
        !Number.isSafeInteger(field.maxLength) ||
        field.maxLength < 36)) ||
    schema.type !== "object" ||
    schema.additionalProperties !== false ||
    !Array.isArray(schema.required) ||
    schema.required.length !== 1 ||
    schema.required[0] !== inputName ||
    Object.keys(definition.connection_bindings).length
  )
    return false;
  const nodes = orderedNodes(definition);
  if (
    nodes.length < 4 ||
    new Set(nodes.map((node) => node.id)).size !== nodes.length ||
    definition.edges.length !== nodes.length - 1 ||
    definition.edges.some(
      (edge) =>
        edge.port !== "success" ||
        !nodes.some(
          (node, index) =>
            node.id === edge.from && nodes[index + 1]?.id === edge.to,
        ),
    ) ||
    !["file.read_csv", "file.read_xlsx"].includes(nodes[0].type) ||
    nodes
      .slice(nodes[1]?.type === "table.filter" ? 2 : 1, -2)
      .some((node) => node.type !== "table.aggregate") ||
    nodes.filter((node) => node.type === "table.aggregate").length < 1 ||
    nodes.at(-2)?.type !== "report.render_pdf" ||
    nodes.at(-1)?.type !== "artifact.output"
  )
    return false;
  const equals = (value: unknown, wanted: Record<string, string>) =>
    isObject(value) &&
    Object.keys(value).length === Object.keys(wanted).length &&
    Object.entries(wanted).every(([key, item]) => value[key] === item);
  if (
    Object.keys(nodes[0].inputs).length !== 1 ||
    !equals(nodes[0].inputs.artifact_id, {
      source: "input",
      pointer: `/${inputName}`,
    })
  )
    return false;
  for (let index = 1; index < nodes.length; index += 1) {
    const node = nodes[index];
    const input =
      node.type === "report.render_pdf"
        ? "metrics"
        : node.type === "artifact.output"
          ? "artifact_id"
          : "table_artifact";
    if (
      Object.keys(node.inputs).length !== 1 ||
      !equals(node.inputs[input], {
        source: "node",
        node_id: nodes[index - 1].id,
        pointer: `/${input}`,
      })
    )
      return false;
  }
  return (
    Object.keys(definition.outputs).length === 1 &&
    equals(definition.outputs.report, {
      source: "node",
      node_id: nodes[nodes.length - 1].id,
      pointer: "/artifact_id",
    })
  );
}

export function activeRun(state: string): boolean {
  return ["QUEUED", "RUNNING", "CANCEL_REQUESTED", "WAITING"].includes(state);
}

export function reportExecutionAvailable(
  revision: { execution_available?: unknown } | null | undefined,
): boolean {
  return revision?.execution_available === true;
}

export function reportArtifact(
  run: Pick<Run, "outputs" | "state">,
): string | null {
  return run.state === "SUCCEEDED" && typeof run.outputs?.report === "string"
    ? run.outputs.report
    : null;
}

export function parseValidation(value: unknown): Validation {
  if (
    !isObject(value) ||
    typeof value.valid !== "boolean" ||
    typeof value.publishable !== "boolean"
  )
    throw new ApiError(0, "DEPENDENCY_UNAVAILABLE");
  return {
    valid: value.valid,
    publishable: value.publishable,
    issues: readIssues(value.issues),
  };
}

export interface CommandIdentity {
  fingerprint: string;
  key: string;
}
export function commandIdentity(
  previous: CommandIdentity | null,
  fingerprint: string,
  createKey: () => string = () => crypto.randomUUID(),
): CommandIdentity {
  return previous?.fingerprint === fingerprint
    ? previous
    : { fingerprint, key: createKey() };
}
