# Working with workflows

Use this guide after [installing and opening the app](../README.md#install-and-start).

## Create a workflow graphically

Choose **Start blank workflow** in the library, name it, then add steps from the
palette. For a file report, connect the following steps in order.

| Step                          | Settings to review                                                                    |
| ----------------------------- | ------------------------------------------------------------------------------------- |
| **Read CSV** or **Read XLSX** | Exact required column names and row limit; for XLSX also the worksheet and header row |
| **Calculate metrics**         | Grouping columns, metric columns, calculation and output names                        |
| **Create PDF**                | Report settings and the incoming calculated metrics                                   |
| **Report result**             | The PDF artifact to expose as the private report output                               |

Add with palette buttons or drag onto the canvas. Select a step to edit it and
choose **Apply step settings** before **Save draft**. The first step and report
output have defaults that you can review in the inspector. **Editing tips** opens
keyboard and connection guidance without taking permanent space from the canvas.

Drag compatible handles to connect steps, or select **From step** and **To step**
and choose **Connect**. Connections establish data bindings and execution order.
Use the reader's table as the calculation input, its metrics as the PDF input,
and the PDF artifact as the result. Another calculation may use a preceding
calculation's table. The supported execution path is linear: one incoming/outgoing
control connection per step, with no branching or loops.

Once the reader is connected to the first calculation, **Filter rows** becomes
available. Choose it to insert the optional filter between those two steps; the
editor reconnects them automatically. Configure its conditions as described below.

**Save draft** preserves settings and node positions. Incomplete drafts can be
saved; validation lists what still blocks publication. Deleting a producer can
leave references that need repair. Once valid, choose **Publish saved draft**,
then **Open workflow and runs** to upload a private input and run the revision.
XLSX runs must match the published worksheet/header selection.

Keyboard users can use the step list, connection selectors and move buttons.
On smaller screens, switch between **Canvas**, **Step list** and **Step settings**.
On desktop, the settings panel scrolls independently.

## Create a Python function workflow

Python steps become available when the app can run your code in isolation.
Start a blank workflow and add **Python function** from the palette. This starts a
JSON workflow; file-reader/report steps belong to the separate report profile.
Add more Python functions to build a linear chain. The editor wires the chain;
each function receives one JSON value and returns one JSON value.

1. In **Start and inputs**, define the **Manual workflow input schema**. Add field
   names and types, mark required fields, then choose **Apply workflow input schema**.
   Workflow inputs are an object. Function inputs/outputs may also be arrays,
   strings, numbers, integers, booleans or null. Use **Advanced JSON Schema** for nested
   schemas and additional supported constraints.
2. Select a function. Define **Function input schema** and **Function output schema**.
   The first function can receive the whole workflow input object or a selected
   required field; later functions receive their predecessor's output. The
   producer's schema must fit the consumer's schema. Required fields, types,
   declared fields and bounds are checked before publication.
3. Write `main(inputs)` under **Advanced: source and explicit review**, or save
   the function and use [natural-language generation](#generate-a-function-with-ai).
   The function must return a JSON-compatible value satisfying its output schema.
   Functions can use the supported Python standard-library modules. Use a connector
   step when your workflow needs an external service.
4. Choose **Apply function settings** and **Save draft**, enter **Test input (JSON
   value)** and choose **Test function**.
   This explicitly executes the current source in isolation and checks its input
   and output. Test representative and failure cases. A test does not publish or
   create a workflow run, and a passing test applies only to those inputs.
5. Read the exact source, check its calculations and schemas, select the review
   checkbox, then choose **Approve reviewed source**, **Apply function settings**
   and **Save draft**. Source edits and applying generated code clear approval.
6. Review **Draft validation**, choose the **JSON result** function and publish
   the valid saved draft. Open its workflow page, fill the typed manual inputs,
   choose **Validate before Run**, then **Run validated version**. Inspect step states and
   the JSON result on the run page.

No input file is needed for this profile. Missing optional fields, null, false,
zero and empty text are distinct values. Numbers use JSON numeric semantics;
transport integers must stay within ±9,007,199,254,740,991. Use strings when exact
large integers or decimal representations are required, and handle them explicitly
inside the function. Nonfinite numbers and non-JSON return values are rejected.

The supported schema dialect uses explicit types, closed object properties and
required fields, array item schemas, enums/constants and numeric/length/item
bounds. References, regular expressions and schema combinators are not supported.
An unprovable connection is rejected; widen the consumer schema or make the
producer contract more precise. Runtime checks still validate actual values.
Custom-source workflows currently block portable export, import and duplication.

### Generate a function with AI

Enable [AI assistance](operations/local-release.md#configure-an-integration) to generate a function proposal. Apply and save the function's schemas first. Under **Describe this
function**, explain its intended behavior, choose an approved **Provider** and
**Model**, review the displayed processing context and consent when required.
Choose **Generate source proposal**, wait for the job and review the proposed
source before applying it. Apply saves a proposal; it never approves, publishes
or runs code. Reopen the function, test it and approve the reviewed source yourself.

Generation sends the description, saved input/output schemas and any explicitly
approved clarification answers. It does not send existing source, surrounding
nodes or run inputs. Schema enum/constant values are part of the reviewed context;
avoid secrets in descriptions and schemas. Existing report-planner suggestions
cannot use custom-source workflows as context. Provider errors and quotas retain
the same durable accounting as report planning; there is no implicit fallback.

## Validate before running

Draft validation checks the graph, bindings, node settings, input/output schemas,
Python syntax/signature and reviewed-source hashes. It reports node/field paths
and source locations where available. Incomplete drafts can still be saved;
publication requires valid contracts and explicit source review.

On a published JSON workflow, **Validate before Run** checks that exact revision
and the supplied values, your current permission, workflow state, installed code
and isolated-runner readiness. Changing inputs or revision invalidates the result.
Run admission repeats the authoritative checks; a successful preflight reserves
no quota and cannot guarantee that later admission will succeed.

Static validation cannot prove that every Python path satisfies its contract or
that a calculation matches your intent. **Test function** executes an explicit
case; every real step checks its actual input and output again. Invalid output,
timeouts and cancellation fail safely with bounded diagnostics. Python nodes do
not retry automatically.

## Filter report rows

With the reader already connected to the first calculation, choose **Filter rows**
to insert a single filter between them. Choose **All conditions** (every condition
must match) or **Any condition** (at least one must match). Use an exact column
name, comparison and literal value.

Review and apply the settings, save, publish and run again. A filtered
PDF states the retained/source row counts and that no temporal filter was used.

Text comparisons preserve spaces and case; `A` and `a` differ. Empty text
can be matched explicitly. Decimal comparisons accept plain exact numbers and
fail on a blank or malformed compared cell anywhere in the source, including
rows that another condition would exclude. Date/time comparisons and automatic
cleaning or skipping of invalid numbers are not included.

If no rows match, the filter succeeds with an empty table, then the calculation
fails with `TABLE_EMPTY`; no PDF is produced. Adding/removing the filter in the
supported report editor reconnects adjacent report steps. Filter values remain
private: filtered workflows currently cannot be exported, duplicated or sent as
context for AI suggestions. Edit an existing filter directly in the graph.

## Save, publish and run

After [starting the app](../README.md#install-and-start), open the URL printed in your terminal and choose
**Sign in to your workspace**. In **Workflow library**, choose **Start blank
workflow**, enter its name and choose **Create workflow**. Use the editor above
to configure and connect the installed steps.

1. Choose **Apply step settings**, then **Save draft**. Review validation issues;
   an incomplete draft can be saved but cannot be published.
2. Choose **Publish saved draft** after validation passes. Publication creates a
   fixed revision; it does not execute it.
3. Choose **Open workflow and runs**. Select a private input with **Select a CSV or
   XLSX file**, wait for **File validated**, and inspect the preview. Its format
   and worksheet/header must match the published reader.
4. Choose **Run report**. Inspect run/step states and attempts. On success, inspect
   computed metrics and choose **Download PDF**. **Cancel run** requests
   cancellation; completed steps remain in history.

To revisit a run, open **Run history** and select its workflow. The picker lists
up to 100 workflows and shows up to 100 runs for the selected workflow. You can
also return to a specific run using its saved URL while signed in.

The report page also provides quick settings. For XLSX, change **Source format**
to **Excel workbook (.xlsx)**, enter **Exact worksheet name** and **Header row
(1–20)**, then choose **Save changes** and publish the changed draft. Uploading an
XLSX file by itself does not change the saved reader. The report page's publish
button is **Publish workflow** or **Publish current draft**, depending on history.

**Save → publish → run** are separate actions. Saved edits do not change published
revisions or start work. Moving a node changes layout, not execution order.
Schedules retain their exact revision; to use a new one, create and activate a
new schedule, then pause the old one.

Saved drafts survive reloads; select your source file again after reloading the
editor. A conflicting edit from another tab requires **Reload saved draft** and
review before replacing local changes. Downloads are private, links are issued
on demand, and artifacts expire (seven days by default). Leave the terminal running `conceptflowai` open during use.

## Calculations and data rules

Use exact source column names, including their case. CSV uses UTF-8, commas and a
first-row header. XLSX uses `.xlsx`, one exact worksheet and a physical header row
from 1–20. Select the sheet/header and inspect the preview before publishing.
Formulas (including cached results), error cells, macros and active workbook
content are rejected; use a workbook containing stored values. `.xls` and `.xlsm`
are not supported. See [file details](developer-tasks.md#files-versions-and-api-contracts) for bounds.

| Calculation                    | Behavior                                                                                      |
| ------------------------------ | --------------------------------------------------------------------------------------------- |
| Sum                            | Adds exact decimal values                                                                     |
| Count (reject empty)           | Counts values in its selected column; blank required cells fail                               |
| Count nonempty                 | Skips empty/whitespace cells in its selected column; counts zero                              |
| Min / Max                      | Returns the smallest/largest exact decimal                                                    |
| Average (exact finite decimal) | Returns an exact finite decimal; a repeating/unbounded result fails rather than being rounded |

Select one or more grouping columns for per-group results, or **All input rows
(one totals row)** for a single total. With a filter, only retained rows enter the
calculation. Count nonempty can return zero for an existing all-blank group; it
does not clean data for other metrics. An empty source/table still fails.
The fixed PDF template supports at most 12 grouping and metric columns combined.

Numbers must be plain decimal values such as `12`, `-0.10` or `1234.56`, without
currency symbols, thousands separators or exponents. Required numeric blanks or
malformed cells fail with a safe row/column error. Refunds and duplicate rows
count normally. If a `currency` column is present, values must use three uppercase
letters; multiple currencies require currency grouping. No conversion occurs.

Decimals are preserved without floating-point rounding. New drafts use `table.aggregate@1.1.0`, which adds whole-table grouping and Count
nonempty. Legacy 1.0.0 remains available; upgrading requires explicit review.
Changes to a name, row limit or file format do not silently upgrade calculations.
If installed code changes, an old publication can become unavailable: review and
publish a new revision, then separately review any affected schedule.

## Reuse a workflow

The library defaults to **Active** workflows. Choose **Draft**, **Published**,
**Archived** or **All** to change the server-side filter, then load more as needed.
Search matches already loaded workflows. Cards show ownership, **Your last run**
and **Your active schedules**; the summaries contain your records only.

**Templates** lets you select an exact version, review its requirements and create
an editable unpublished draft. For an incompatible version, choose **Create
setup draft** to preserve its settings for repair. A copy never installs code or upgrades itself when the
catalog changes. This is an operator-curated catalog; user publishing and a
marketplace are not available.

For supported report definitions without private filter constants or custom code,
export a workflow as portable JSON, use **Import
workflow** to preview it, enter a new name and choose **Import as draft**.
**Duplicate saved draft** uses that same reviewed process. Copies preserve supported
settings and node versions, but omit private files, account permissions, layout,
publications, runs and schedules. Select fresh inputs, review and publish yourself.
Unsaved edits are not copied. After an uncertain response, **Retry draft import**
reuses the captured request; check the library before creating another copy.
Review authored names/descriptions/column labels before sharing an export.
Filtered and custom-source definitions currently block portable export,
duplication and import to protect their private values and code.

Choose **Archive workflow**, review its effects and confirm. Archiving makes it
read-only, blocks new runs and pauses all its schedules, including those owned by
other workspace members. Accepted work can finish and history remains available.
**Restore workflow** permits editing and new runs; schedules remain paused until
their owners explicitly reactivate them. Unfiltered archived workflows can still
be exported/duplicated subject to the same privacy rules.

## Use AI assistance

When configured by your operator, choose **Describe a workflow** from the library,
or **Suggest saved-draft changes** on a saved unfiltered draft. You can attach
**Optional CSV or XLSX context**; for XLSX, select its worksheet/header. Describe the columns, grouping and result you
want. Review what information will be sent and explicitly submit the request.
Answer any clarification questions, then inspect the proposed steps and settings.
Apply only a proposal you accept; save, publish and run remain separate actions.

Describe the intended input columns, conditions, calculations and output. Use
explicit literal values when requesting a filter. Existing filtered definitions
are edited directly in the graph and are not sent as planning context.

An AI proposal can be wrong. Review its source, columns, exact filter values and
calculations. The planner supports the installed report steps; asking for an
unimplemented connector, branch or email node does not install it. Provider keys
belong in private operator configuration, never in the browser. See
[AI configuration and provider coverage](operations/local-release.md#configure-an-integration).

## Send a report by email

When email is configured and your account address is verified, open a successful
PDF run and choose **Send report · review message**. Review the exact sender, your recipient
address, subject, message and application link, then approve it explicitly.
For recurring notices, open **Delivery authorizations** on the saved workflow.
Review the published revision, sender, recipient and message template. Set an
expiry and send limits, then choose **Grant standing authorization**. Select
that authorization when preparing each matching notice. You can revoke it from
the same page.

The standalone account has no verified address. Email notices require a verified account in the server setup.

The message contains a link to the report and goes to your own verified address. The recipient still needs normal application
authorization. Email status is separate from run status: **Accepted** means the
provider accepted submission, not that it reached an inbox. **Outcome unknown**
requires investigation; it is not automatically resent. The supplied checkout has
no real sender configured. See [email setup and supported adapters](operations/local-release.md#configure-an-integration).

## Set up recurring reports

Start with a published report. The local app handles scheduling while it is running.

1. Open **Inputs** and create a collection with an explicit CSV/XLSX format and
   required columns. XLSX policies also need an exact worksheet/header selection.
2. Upload a matching file, wait for validation, and choose **Add validated file to
   collection**. A preview/sample upload alone does not enroll it.
3. Open **Schedules**, choose the workflow's exact published revision and the
   compatible collection, then set an interval or daily/weekly/monthly recurrence
   and an IANA timezone. Review **Preview next occurrences** and save the schedule.
4. Review its activation scope and explicitly choose **Activate reviewed schedule**.
   Saving the schedule alone does not activate it.
5. Add a fresh eligible file for each occurrence. Inspect schedule history and
   attention messages; pause it when needed.

A successful source parse consumes its file even if a later calculation fails.
Empty queues and overlapping runs do not reuse the last file. Editing/publishing
a workflow does not redirect an existing schedule to the new revision. Archiving
pauses all its schedules and JSON triggers; restoring leaves them paused. Scheduled reports do not
automatically email their output.

## Start from a webhook or JSON timer

Start with a published [Python function workflow](#create-a-python-function-workflow)
or a published JSON workflow with connector steps. Open its workflow page and find **Webhook and
scheduled starts**. Each trigger belongs to its creator and pins an exact published
version; editing or republishing does not redirect it.

For an incoming request, name the trigger, choose **Authenticated webhook** and
**Create paused trigger**. Copy its one-time token into the calling application's
secret storage before dismissing it. Review the pinned version/input scope, select
the review checkbox, then choose **Activate reviewed trigger**. Creation alone
does not permit execution.

In this local release the caller must be able to reach your local API; public
hosting and webhook ingress are not configured. The caller sends a POST to the
displayed `/api/v1/hooks/{trigger_id}` endpoint:

| Part              | Required value                                                              |
| ----------------- | --------------------------------------------------------------------------- |
| `Authorization`   | `Bearer` followed by the private webhook token                              |
| `Content-Type`    | `application/json`                                                          |
| `Idempotency-Key` | A new unique key for each intended run                                      |
| Body              | The workflow's typed input object, without a `revision` or `inputs` wrapper |

Retry an uncertain response with the **same key and identical body**; changing the
body with that key conflicts. A successful response admits a run for the local app to execute. A browser session does not substitute for the
bearer token. Never place the token in a URL, source repository or logs. It cannot
be retrieved later; if lost, use **Revoke… → Revoke permanently** and create a new
trigger. **Pause** stops admissions while preserving the token for a later review.

For recurrence, choose **Schedule with fixed JSON inputs**, configure its interval
or daily/weekly/monthly rule and IANA timezone, and enter the values under **Saved
inputs for every occurrence**. **Use current manual inputs** copies the values
currently entered above. Choose **Create paused trigger**, inspect **Preview next
occurrences**, review its saved inputs and activate it separately. These values are
reused deliberately for every occurrence; file-report schedules continue to require
a fresh enrolled file.

Inspect the trigger's next occurrence and safe attention code. Missed occurrences
beyond the allowed grace period and occurrences overlapping an active workflow
run are skipped rather than replayed as an unbounded backlog.
Archive pauses triggers and blocks new admissions; accepted runs can finish.
Restore leaves triggers paused. Revocation is permanent; to change a revision,
schema, timer inputs or recurrence, create and review a replacement trigger.

## Connect a mailbox

When enabled, **Workspace tools → Mailbox connections** lets you review a grant for an operator-approved
IMAP account and folder. Review the exact account, folder, file format and
collection before activating it. With **New messages only**, the first import
records the mailbox's starting point. Later imports pick up new arrivals.
Importing existing messages requires separate consent. Use **Start import**
for a manual read. If you enable polling, the first poll is due immediately
upon activation. Manual imports and polling share a daily request allowance.

CSV/XLSX attachments go through the same private validation before collection
enrollment. An active schedule can consume newly enrolled files. Source
receipts deduplicate imports across reconnects. Inspect import
history before a linked manual retry; pause or permanently revoke the grant when
it is no longer needed. The adapter uses TLS and does not change/delete mailbox
messages or send mail. No real mailbox is configured in the supplied checkout.
Cloud/API/database workflow accounts use the separate **Connectors** page;
see [workflow connectors](#connect-workflows-to-external-services) and
[connection setup](operations/local-release.md#configure-an-integration).

## Connect workflows to external services

Open **Connectors → Operation catalog** to browse 80 versioned operations across
Google Drive, Google Sheets, OneDrive, SharePoint, Teams, Slack, Notion,
Salesforce, HubSpot, HTTPS JSON, PostgreSQL, MySQL and SQL Server. Each entry
describes its exact inputs, default results, permissions, pagination and limits.
**CONTRACT** entries cannot execute; **AVAILABLE** means the implementation
exists. It can appear while the feature is disabled and does not establish that
the broker, optional driver or provider account is configured or live verified.

After your operator configures an account policy, use **Account grants** to
name it, select **Configured policy**, and choose **Create draft account grant**.
For an OAuth account, choose **Sign in with provider**. Review the exact account
scope, check the review box, then choose **Activate account grant**. Credentials
stay in a separate broker; never paste them into a workflow, prompt or function.

Use a connector operation in a typed JSON Canvas workflow, bind its account
alias, and declare compatible argument/result schemas. It can connect to other
JSON/Python steps. It uses no uploaded report file and cannot be mixed with the
CSV/XLSX-to-PDF report profile. Validate, save, publish and run as usual.

Reads use the active account grant. Writes pause for review of the exact
resolved account, destination and arguments; choose **Approve external action**
or **Deny action** in the run. A write marked **UNKNOWN** may have happened at
the provider. Check the destination before creating another run; it is never
automatically resent. Use **Pause grant** or **Revoke grant** when access is no
longer needed. Provider-side app revocation is separate.

For exact operations, provider limits and account setup, see the [connector catalog](connectors.md).

## Usage and notifications

**Workspace tools → Usage** shows the workspace's configured quotas and reservations. AI reservations
can conservatively remain charged when dispatched usage is unknown; the ledger
is admission accounting, not a provider invoice. Daily limits use UTC. Review the
provider policy and current budget before testing live calls; do not reset the
ledger to bypass a limit.

**Notifications** shows up to 100 of your failure and attention notices from
the past 30 days. Mark a notice as read to acknowledge it. Open the related
operation to investigate or resolve it. Feature controls
and navigation depend on your permissions and the operator's configuration.
Open **Workspace tools → Workspace deletion** as the owner to review a deletion request.
The [workspace-erasure runbook](operations/workspace-erasure.md) covers the request and recovery process.
