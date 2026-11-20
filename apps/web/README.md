# Local workflow web application

React/TypeScript with Vite, React Router and TanStack Query. The supported journey
uses the shared report definition: create a named workflow, edit grouping/row
limits, upload and validate a CSV or XLSX workbook, publish, run, inspect progress and download the
private result. The graphical builder also creates a workflow from a blank draft.
AI planning is available when the operator configures an enabled model provider.
Email requires an operator-configured verified sender. An actual run remains the
evidence for successful execution.

The sidebar shows the current workspace name. If your account has access to
several workspaces, select a name to switch. Use **Workflows**, **Templates**
and **Run history** for everyday work. Expand **Workspace tools** for account
and workspace management.

Choose **Describe a workflow** in the library or **Suggest saved-draft changes**
from an unchanged saved report. Select a configured provider/model, describe the
outcome and optionally attach a validated private CSV or XLSX workbook for column-name context.
External processing requires explicit consent for the selected prompt, saved
draft, selected worksheet/header-row metadata and column names. Source data rows,
filenames and file bytes stay outside model context. Changing the
request, provider, model, worksheet, header row or context requires renewed consent.

Planning requests remain available in history and poll while queued or running.
Cancel a pending request, answer clarification questions, or review the proposed
steps, assumptions and server-derived changes. **Create this draft** and **Apply
changes to draft** are explicit actions; publishing and running remain separate.
Stale or expired proposals require a fresh request against the current draft.
Read-only members can review requests but cannot create or apply changes.

A successful private PDF run can prepare an email notice when live delivery is
enabled and the signed-in user's email is verified. Select an approved sender,
review the exact sender, recipient, subject, plain text and authenticated report
link, then explicitly approve that payload. The initial scope sends no attachments
and provides no arbitrary recipient, CC or message-body input. An email provider's
acceptance is recorded separately from the report run and does not confirm inbox
delivery. Unknown outcomes offer evidence reconciliation without resending; only
definitive nonacceptance can offer an explicit retry within the original limits.

**Delivery authorizations** on a saved workflow opens standing authorization
management. Review the server's fixed notice template, published version, verified
address, sender identity, expiry and send bounds before granting a scope. A grant
must be explicitly selected when preparing a matching report notice. It does not
create a schedule or authorize a changed workflow/address. Existing grants remain
visible and revocable if provider setup is later disabled. Missing setup is shown
without an enabled sending action.

Under **Workspace tools**, **Usage** is available to workspace owners, admins and builders. It shows current
run concurrency, daily planning and delivery allowances, active reservations and
accounted usage using the server's authoritative remaining values. Daily windows
reset at the displayed UTC instant. Private file storage is an observed account
total without an aggregate storage quota. Unpriced monetary usage is shown as
unknown; it is neither zero nor a provider invoice. Blocked accounting and disabled
features remain explicit.

**Inputs** and **Schedules** are available to workspace owners, admins and
builders. Create an immutable CSV/XLSX collection policy, upload and validate a
file, then explicitly enroll it with **Add validated file to collection**.
One-time workflow samples are never enrolled automatically. Matching content is
flagged within the selected collection before another intentional enrollment.
Assignments show AVAILABLE, RESERVED, CONSUMED, QUARANTINED and NEEDS_ATTENTION
states. Release requires explicit confirmation and server verification that the
former run is terminal/fenced and its source never successfully consumed the file.

Save a schedule by choosing a published version explicitly, a compatible
collection, an IANA timezone and an interval/daily/weekly/monthly recurrence.
Review server-calculated UTC/local occurrences before saving. A separate
activation review binds the exact workflow execution hash, collection policy,
recurrence and effective run limits to an exact ETag and scope hash. Later
publication never redirects that schedule. DST gaps skip, folds use the earlier
offset once, and monthly dates absent from a month skip. Intervals follow elapsed
UTC time from their explicit UTC anchor. Downtime uses bounded latest-within-grace
handling, overlapping occurrences skip, and empty queues create no run or last-file
reuse. Activation grants no automatic email or external action.

Disabling recurring reports preserves read/history, pause and eligible input
release controls. Resuming a collection does not reactivate schedules. Queue and
occurrence histories use stable cursor pagination; refresh preserves visible
assignments. The initial collection/schedule lists are bounded to 100 records.

Under **Workspace tools**, **Mailbox connections** is available to owners, admins and builders. Choose an
operator-approved IMAP account/folder and an active input collection you own;
credentials stay on the server. Prepare a draft grant, then review and explicitly
activate its exact source identity, credential/policy version, collection policy,
read start, expiry and request/byte/message bounds. New-only mode establishes its
baseline during the first import and skips messages already present then.
Including existing messages requires separate consent tied to the current scope.
Imported CSV/XLSX attachments are privately scanned and only compatible receipts
are enrolled; already active schedules may consume those inputs.

Manual imports are the default. Optionally choose a reviewed 5–1,440 minute
interval that fits the server's minimum affordable cadence. Activation pins that
interval and makes the first poll due immediately; its worst-case daily request
allowance is shown before approval. Manual and interval imports share one quota.
Polling history records accepted or skipped UTC slots, with at most one latest
due slot considered after downtime. Next-poll time and history refresh while the
grant is active. Failed or uncertain automatic reads pause the grant until its
outcome and exact scope are reviewed; they never resume themselves.

Follow each import's queued/read/scan/finalization states and per-file receipts.
Cancellation fences further work but does not erase
earlier stored files/enrollment or refund charged requests. Failed, cancelled or
attention-required imports offer an explicit linked retry only after the current
grant and existing receipts are reviewed. No retry is automatic. Pause and permanent
revocation remain available when the feature is disabled; reconnect prepares a new
reviewed grant rather than reviving revoked authority. Missing operator setup is
shown without an enabled connection/import action. Initial lists show at most 100
grants/imports/file receipts; raw source cursors, storage keys and tokens are not
displayed or accepted by these forms.

**Notifications** shows the signed-in account's current failure and attention
notices within the workspace. The inbox is bounded to the latest 100 notices from
the last 30 days; resolved items may disappear. Sidebar unread counts use that same
actor/workspace-scoped query and refresh every 30 seconds while the workspace is
active. Select current unread notices or mark one read, with durable idempotent
read receipts. Marking read does not resolve or retry the related operation.
Related-item links accept only the supported application routes with canonical
UUIDs; external/provider URLs, queries and malformed targets are never followed.
These are private in-app notices; the inbox does not initiate email or push sends.

Under **Workspace tools**, the owner can open **Workspace deletion** at
`/app/workspaces/{workspace_id}/deletion`. This is an
independently authenticated plan/status page. It remains addressable by workspace
reference without requiring workflow/file access or a workspace-list entry.
The owner reviews observed record counts, active work, uncertain external effects,
signed-URL/worker bounds and the backup notice, checks explicit intent and types
`DELETE` exactly. The request uses the reviewed lifecycle ETag, plan hash and a
stable retry key; stale plans require a new review. Disabled requests still allow
owner preview/status. A DELETING workspace shows a fence banner and does not mount
content pages. The current operation records FENCED/AWAITING_OPERATOR: it supplies
no undo/resume control and makes no physical file, content or backup erasure claim.
Do not submit this request against the shared development workspace during smoke
verification.

Choose **Start blank workflow** in the library or **Edit graph** from a saved
report. Add CSV or XLSX, aggregation, PDF and report-result steps with palette buttons or
drag them onto the canvas. Select a step, configure it and apply its settings
before saving. Metric/grouping names can refer to columns produced by an earlier
aggregation. The PDF template supports at most 12 grouping and metric columns.

Connect compatible output/input handles, or use **From step**/**To step** controls.
A connection changes both control order and its data binding. The profile is
linear: one incoming/outgoing control edge per step, with no branches or loops.
Aggregations may feed another aggregation's table input or a PDF's metrics input.
Choose the first step and report result in the inspector. Adding the first CSV
and report-result steps supplies useful defaults. This browser flow takes one
private CSV or XLSX selected on the report page.

For XLSX, explicitly configure the source format, exact worksheet name and physical
header row (1–20). The workbook preview numbers physical rows to help identify the
header. A sole eligible visible worksheet may be preselected from server metadata;
multiple worksheets require a deliberate choice. The selection is saved in the
source node, and changing it requires saving and publishing before running. The
selected file format, worksheet and header must match the saved source step.
XLS/XLSM, macros, formulas, external relationships and merged cells in the selected
header/data are unavailable; use plain data values in a supported workbook.

The step list, connection controls, move buttons and inspector support editing
without dragging. Compact screens switch between canvas, list and settings views.
Deleting a step or disconnecting control flow leaves unresolved data references
visible until repaired. Incomplete drafts can be saved; publication uses the
server's full validation. Save submits one bounded domain-operation batch with
the exact draft ETag. Stale editing/publication requires explicit reload. Canvas
coordinates live only in canonical `ui` layout; React Flow objects are a
projection rather than the execution contract. After publishing, open the report
page to upload, preview and run.

From the repository root:

```sh
pnpm --filter @conceptflowai/web dev
```

The development server uses `http://localhost:8000/app/` and proxies `/api` and
`/health` to the Python API on `127.0.0.1:8001`. Use the root Make commands to start
the API and workers. Keep application, OIDC and object-storage origins set to
`http://localhost:8000`. Cookies remain Secure/HttpOnly; browser requests use the
same origin and receive CSRF configuration from the session API. No tokens or
private files are stored in browser local storage.

`pnpm --filter @conceptflowai/web build` creates `dist/` with `/app/` asset URLs
for the Python server's static mount. Development proxying is not a production
reverse proxy.

Checks:

```sh
pnpm --filter @conceptflowai/web typecheck
pnpm --filter @conceptflowai/web lint
pnpm --filter @conceptflowai/web format:check
pnpm --filter @conceptflowai/web test
pnpm --filter @conceptflowai/web generate:api:check
pnpm --filter @conceptflowai/web build
```

HTTP model types, including run steps and attempts, in `src/generated/api.d.ts` are mechanically generated from
FastAPI; regenerate with `pnpm --filter @conceptflowai/web generate:api` after
backend schema changes. Workflow definitions use the existing shared generated
contract. Validation and preview endpoints expose untyped JSON in OpenAPI; the
client keeps small view projections for those responses and validates validation
summaries before showing publication availability. Run labels and metric producer
selection use the run's immutable published revision, including canvas-generated
step IDs. Expand a step's attempt history for safe outcomes, timestamps and
row/column error locations.

Idempotency keys survive uncertain retries for the same command. Exact draft/run
ETags are preserved for mutations. An edited draft cannot run until its definition
hash matches the selected published revision. The browser derives signed-upload
Content-Length from original file bytes; the other returned signed headers are
preserved. Upload checks validate supported CSV/XLSX structure and content, not antivirus or
business-value validation. Backend authorization, publication, file integrity and run limits
remain authoritative.

The workflow library paginates, and search applies to loaded workflows. The run
picker currently shows up to 100 workflows and each history view shows up to 100
runs; individual run URLs remain directly addressable. File selection is local to
the open editor; reloading preserves the saved workflow but requires choosing a
file again. No full accessibility conformance or pilot usability claim is made by
unit/type checks; the complete journey requires live-browser verification.
