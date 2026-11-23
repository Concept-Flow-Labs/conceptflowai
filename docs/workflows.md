# Working with workflows

Use this guide after [installing and opening the app](../README.md#install-and-start).

## Create a workflow

Choose **Start blank workflow** in the library. The builder opens with **Add
connector node**, **Add Action Node**, and **Add AI Node**. Use **Save draft** at
any point.
The first save assigns `No Name - <count>` if the name is blank.

Select a node on the canvas to open its setup. Use Tab to focus a node and
Enter to select it. Drag nodes to arrange the canvas and connect compatible
ports. Canvas controls provide zoom and **Fit View**.
On desktop, use **Hide sidebar** to widen the canvas and **Show sidebar** to
bring back the workspace navigation.
Choose **Full screen** to expand the canvas and **Exit full screen** to return.

- For a connector, select an approved account, enter its approved HTTPS URL and
  choose **Save node**. The response is available as JSON text for the next
  Action. Create an account grant under **Connectors** if one is needed.
- For an Action, [configure an AI provider](../README.md#configure-ai-assistance)
  and describe the work and the result you want in **Action chatbot**. The
  chatbot asks plain-language questions about decisions that affect the result.
  Choose **Generate code** when it confirms the requirements. The generator
  chooses key names and uses the preceding step's output to make the new
  Action's input compatible. **Test Action** opens automatically and shows
  **Generated Python code**. Supply JSON, choose **Test**, and review the
  output. Choose **Save node** to accept that code or **Back to chatbot** to
  revise the requirements and repeat. Select the Action on the canvas to view
  its code again.
- For an AI Node, write **Instructions** and choose **Save AI Node**. The node
  analyzes the workflow input or the previous step’s result and returns text.
  [AI Node setup](#ai-nodes)

**Concept Flow AI Bot** reports progress, graph validation errors and safe
field-name mappings. A mapping can change key spelling, such as `customerId`
to `customer_id`, while copying the value. The Bot reports incompatible
types or ambiguous mappings that need revised requirements.

With validation clear, choose **Run Workflow** to try the saved draft. The
typed form marks invalid inputs and shows a matching example. Draft runs can
execute isolated Actions, approved connector reads, and configured AI Nodes.
Previews have their own run history. Choose **Save and publish**
to create a fixed version. You can keep the assigned name and rename the workflow
later through **Edit**. **Workflows** lists published versions. **Draft
Workflows** lists unpublished drafts and newer edits to published workflows.

## AI Nodes

[Configure an AI Node model](../README.md#configure-ai-nodes) to enable **Add AI
Node**. In a blank workflow the builder creates a required `text` input. When
you add the node after another step, it uses that step’s declared JSON output.
The result is a string available to later nodes or as the workflow’s
`result`. AI Nodes can share a JSON workflow with Actions and
connectors. File-report workflows use a separate execution profile.

Enter up to 4,000 characters of instructions. Each run sends the bound JSON
value and instructions to the pinned OpenAI Responses model. The runtime
allows up to 24 KiB of serialized input within the provider request’s total
size limit. Each node has a 60-second ceiling and makes one request with up to
1,024 output tokens. AI Nodes are available in previews and published runs.
Export and duplication of workflows containing AI Nodes require portable model
policies and are currently unavailable.

For split-service deployments, set the same dated OpenAI model ID in
`AI_NODE_MODEL` for the API and runtime worker. Set it for the scheduler too
when using JSON timers. Put `AI_NODE_API_KEY` in the runtime worker’s private
environment. Apply `PLANNING_EXTERNAL_PROCESSING_ALLOWED` and
`PLANNING_EXTERNAL_WORKSPACE_DENYLIST` consistently to the API and runtime
worker. These settings govern model processing for AI Nodes.

## Edit a workflow in the graph editor

Open the graph editor from the builder or by choosing **Edit** on a saved graph workflow.

The editor appends new nodes in sequence until you add a branching node.
To change connections manually, drag between compatible handles or select **From step** and **To
step**, then choose **Connect**. To build a file-based report, describe your
input and desired result in [AI planning](#use-ai-assistance) or
[import a compatible workflow](#reuse-a-workflow). You can edit saved report
steps in the graph editor.

**Save draft** preserves settings and node positions, including incomplete work.
**Draft validation** lists issues to resolve before publication, such as a
missing connection or a reference to a deleted step. Once the draft is valid,
choose **Publish saved draft**. [Run the published version](#save-publish-and-run)

Use the step list, connection selectors and move buttons for keyboard editing.
On smaller screens, switch between **Canvas**, **Step list** and **Step settings**.
On desktop, the settings panel scrolls independently. Choose **Fit View** in
the canvas controls to bring the workflow’s steps back into view.

Choose **Full screen** to expand the canvas. The toolbar keeps **Save draft**
and **Revert changes** available. Use **Add steps**, **Step list**, **Settings**,
**AI activity** or **Draft** to open a floating panel. Select its button again to close it.
**Step list** includes connection controls. **Draft** includes validation,
the name and description fields, and publishing. **Workflow actions** stays
visible above the canvas. Choose **Exit full screen** or press **Esc**
to return to the standard editor. Draft edits and the canvas zoom carry across
both views. If the browser blocks native full screen, the editor fills the
browser viewport.

### Conditional Nodes

Select **Conditional Node** from **Available steps** in the graph editor.
Under **Check a value from**, choose the workflow input or an earlier step.
Select a **Field** and **Condition**. For comparisons, choose **Text** or
**JSON** and enter a value of the matching type. For example, `5` under JSON is
a number, and `5` under Text is a string. **Exists** checks whether the field
is present, including when its value is `null`. Choose **Save condition**.

Add the steps for each route. Drag from **True** and **False** to their first
steps, or use **Connect steps** in the step list and select a **Route**.
Each route can end independently or rejoin at a Merge Node. Routes can contain
Action, Connection, AI, and branching nodes. If a branch follows a JSON
step, the first branch step receives data from the preceding JSON step by
default. Use **JSON input binding** in **Step settings** to select the
workflow input or the preceding output for that step.

Choose a **Result step** that runs on both routes, or choose the Conditional
Node to return `"true"` or `"false"`. Run history marks bypassed steps
**Skipped**. Open **Attempt history** on a completed step to see its output.

### Multi-Conditions Nodes

Select **Multi-Conditions Node** from **Available steps**. Choose the field to
check, then add up to 10 distinct case values. Choose **Text** for strings or
**JSON value** for a number, boolean, or `null`. Case values must match the
field’s type. Comparisons match the value exactly and text matches are case
sensitive.

Choose **Save cases**, then connect every case and the **Default** route. The
node selects one matching case or takes **Default** when no case matches. To
remove a case, disconnect its route first.

### Merge Nodes

Add a **Merge Node** after building the routes. Under **Branch to merge**,
choose the Conditional or Multi-Conditions Node and select **Save merge**.
Connect the last step of every route to the Merge Node. You can connect a
route directly to the merge to carry through the workflow input or the
preceding step’s value.

Connect the Merge Node’s **value** output to the next step. The result comes
from the selected route, and the next step runs once. Each route must produce
a value that fits the merge’s **Output schema**. The editor infers that schema
from the first connection unless you set it yourself. You can use a step after
the merge as the workflow’s **Result step**.

## Edit an existing graph workflow

1. Open **Workflows**, find the workflow, and choose **Edit** on its card.
   The workflow title opens its overview and runs.
2. Select a step to change its settings, or use **Workflow details** to edit
   **Name** and **Description**. Apply any step settings and choose **Save draft**.
   The library displays the saved name and description when you return.
3. When you want to run the changes, resolve any issues under **Draft validation**
   and choose **Publish saved draft**. Earlier revisions and their runs retain
   the workflow definition they used.

Workspace owners, admins and builders can edit active workflows, including ones
that already have a published version. Operators and viewers have read-only
access to the draft. For an archived workflow, an owner, admin or builder can
choose **Archived** in the library and **Open**. In the editor,
choose **Restore workflow** in **Workflow details** before editing.

## Create a Python function workflow

In existing graph workflows, Action Nodes run Python in isolation. To generate and test one:

1. Add an **Action Node**, enter its **Requirements** and choose **Generate
   function**. Add further Actions for each transformation. The editor passes
   the preceding step’s JSON output into each new Action.
2. Edit **Python code** in the Action and choose **Review & save with AI**.
   If AI suggests corrections, inspect them and choose **Save reviewed code**
   or **Keep editing**. Use `main(**kwargs)` for named object fields or
   `main(inputs)` for the whole value. Return a JSON-compatible value.
3. Choose **Schemas, approval & testing** to see the declared schemas and
   saved source. To change schemas, choose **Apply function settings** and
   **Save draft** after editing them. Enter **Test input (JSON value)** and
   choose **Test function**. The test
   executes the source in isolation and validates the result for those inputs.
4. Select the source review checkbox and choose **Approve reviewed source**,
   **Apply function settings** and **Save draft**. Editing or regenerating the
   code clears approval.
5. Review **Draft validation**, choose the **Result step** and **Download
   format**, and publish. On the workflow page, supply the typed inputs and
   choose **Validate before Run**, then **Run validated version**.

**Download format** applies to the selected result step, including connector steps.
**JSON file** saves its value as UTF-8 JSON. **PDF document** lays out the value
as printable text across up to 200 pages. Characters outside the PDF font’s
Western European character set appear as Unicode escapes. Both formats work with any JSON type.
**File returned by step** uses the filename and contents supplied by the step.
For a text file, declare an object output with two required string fields,
`filename` and `content`. For example:

```python
def main(inputs):
    return {"filename": "result.txt", "content": inputs["text"]}
```

For binary data, use a string field named `content_base64` in place of
`content`. Use a filename of 1–120 characters starting with a letter or digit.
Spaces, dots, underscores and hyphens are allowed inside the name. The encoded
result must fit the workflow’s inline output limit. The run page builds the
download on demand from the saved value and also offers the original JSON.
The spreadsheet **Create PDF** step is for rendering calculated table reports.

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

On an **Action Node**, enter **Requirements** that describe the intended
behavior and expected result. Choose **Generate function**. The app saves
the requirements and uses them with the connected steps to infer input and
output schemas. It checks that the proposed input accepts the preceding value
and that the proposed output satisfies existing consumers. A first Action with
blank inputs also sets up the manual run form.

The app applies a validated function proposal to the draft and gives the Action
a short AI-generated name. The canvas and both **Connect steps** dropdowns
display that name. Follow the steps in
**AI activity** and edit the generated source under **Python code** on the
Action. Its input and output schemas are in **Schemas, approval & testing**.
If a connector contract differs from its neighbor, the canvas can add an
Action that adapts the data. The generator treats missing values as runtime inputs. When a
connection or available capability prevents generation, the Action shows the
blocker.

Resolve **Draft validation** issues and approve the exact source before
publishing. Draft generation does not publish or run the workflow.

Action generation sends requirements, saved Action schemas and declared schemas
of connected values, including schema enums and constants. When you choose
**Review & save with AI**, the app sends the edited source and its two declared
schemas to the configured model. Keep credentials out of code sent for review.
AI review accepts up to 16 KiB of source. The review keeps the schemas fixed and
checks formatting, syntax, the `main` signature and likely runtime issues. The
server compiles the response and verifies the signature before it can be saved
with an updated Action name.
**Test function** runs saved source with inputs you supply.

Use **Settings** to change the model or external-processing permission.
Report planning asks for consent to its own context.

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

With the reader already connected to the first calculation, select the reader
and choose **Add report filter**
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

For workflows in the graph editor, use the steps below. The guided builder uses
[Run Workflow and Save and publish](#create-a-workflow).

In the canvas, apply your step settings, then choose **Save draft**. Review
**Draft validation** and resolve any issues before choosing **Publish saved
draft**. Publication creates a fixed revision that you can run repeatedly.
Choose **Open workflow and runs** to run the current published version.

- **Typed inputs.** Fill in the form for that revision. Choose **Validate before
  Run**, then **Run validated version**. A successful run displays the selected
  **JSON result**.
- **File inputs.** Use **Select a CSV or XLSX file**, wait for **File validated**,
  and inspect the preview. Its format and worksheet/header must match the
  published reader. Choose **Run report**. On success you can inspect the
  calculated metrics and choose **Download PDF**.

The run page shows step states and attempts. **Cancel run** requests
cancellation and preserves completed steps in history.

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

Saved drafts survive reloads. If the workflow uses a file, select it again after
reloading the editor. A conflicting edit from another tab requires **Reload saved draft** and
review before replacing local changes. Downloads are private, links are issued
on demand, and artifacts expire (seven days by default). Keep the terminal running
`conceptflowai start` open while using the app.

## Debug an Action from a run

Open a run you started and expand **Attempt history** on a Python Action. From
the guided builder, choose **Open draft run details** after starting a preview.
Choose **Action input** to see the JSON passed to the function. This can differ
from the initial workflow input when the Action consumes an earlier step’s
output. For a successful step, **Step output** shows its recorded result.

If you can edit the workflow, choose **Use input in Action test** to open that
Action in the current draft with the recorded input filled in. Review or edit
the input, update the Action as needed, save the draft, and choose **Test
function** in **Step settings**. The sandbox executes only this Action. Source
approval and publishing remain separate steps. Return to the original history
with **Back to source run**.

An input is available after the worker records its digest and while the stored
run data can reproduce that digest. This applies to successful and failed
Action attempts that reached input resolution. The test does not resume the
original run or rerun its connector operations.

## Resume a failed workflow

Open your failed JSON run or draft preview and choose **Resume failed workflow**
under **Workflow recovery**. This creates a linked continuation with the original
inputs and saved workflow version. The timeline shows reused results, preserves
skipped routes, and starts new execution at the first failed step on the selected
route. **View the original failed run** opens the source timeline and effect
history. Repeating the request for the same failed run opens its existing
continuation. If that continuation fails, open it to resume again.

After an external write has succeeded and its step has completed, resume reuses
the saved result. A write that failed or has an uncertain outcome requires you
to check the destination and review the original effect before starting new work.
Any later write still requires its own approval. Resume rechecks permissions,
account grants, and the original node implementations. When a change to inputs,
code, or an installed implementation requires a different snapshot, use a new
validated run. File-report recovery uses new validated input and a new run.

Operators can use `POST /api/v1/runs/{run_id}/resume` with the source run’s exact
`If-Match` ETag, an `Idempotency-Key`, and the usual session and CSRF headers.
The response identifies the continuation in `Location`.

## Calculations and data rules

For a file workflow, **Calculate metrics** accepts the table from **Read CSV**,
**Read XLSX**, **Filter rows** or a preceding calculation. Select the grouping
columns, metric columns, calculation and output names. **Create PDF** uses the
resulting metrics. **Report result** selects the private PDF output.

Use exact source column names, including their case. CSV uses UTF-8, commas and a
first-row header. XLSX uses `.xlsx`, one exact worksheet and a physical header row
from 1–20. Select the sheet/header and inspect the preview before publishing.
Formulas (including cached results), error cells, macros and active workbook
content are rejected; use a workbook containing stored values. `.xls` and `.xlsm`
are not supported. See [file details](development.md#files-versions-and-api-contracts) for bounds.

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
malformed cells fail with a safe row/column error. Calculations include negative
values and duplicate rows. If a `currency` column is present, values must use three uppercase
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

ConceptFlowAI starts with an empty workflow library. Use **Start blank workflow**
to create your own graph, or **Import workflow** to reuse a compatible definition.
Installations with a curated catalog also show **Browse templates**. Review an
exact version there before creating an editable draft.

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

### Archive a workflow

From the workflow card, choose **Edit**. In **Workflow details** at the top
of the editor, choose **Archive workflow** and confirm. Archiving makes the draft
read-only, blocks new runs and pauses all its schedules, including those owned
by other workspace members. Accepted work can finish and history remains available.
**Restore workflow** permits editing and new runs; schedules remain paused until
their owners explicitly reactivate them. Unfiltered archived workflows can still
be exported/duplicated subject to the same privacy rules.

### Delete a workflow

Choose **Edit** from the workflow card. For an archived workflow, choose
**Archived** in the library and **Open** from the card. In the
editor, choose **Delete workflow** in **Workflow details**, and confirm with
**Delete permanently**. Workspace owners and admins can delete any workflow in
their workspace. Builders can delete workflows they own.

Deletion removes the saved draft and the workflow from all library filters.
You can no longer open, export, run or restore it. Its schedules and triggers
stop starting runs. Accepted runs can finish, and their owners can still use
existing run links to view results while those results are retained. The
deleted workflow identity and published snapshots are retained internally for
historical records. Uploaded inputs remain available under their usual access
and retention rules.

## Use AI assistance

When configured by your operator, choose **Describe a workflow** from the library,
or **Suggest saved-draft changes** on a saved unfiltered draft. You can attach
**Optional CSV or XLSX context**; for XLSX, select its worksheet/header. Describe
your columns, grouping and desired result. New proposals use your request and
the selected headers. The planner can ask for field names or other details.
Review what information will be sent and explicitly submit the request.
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

Report email requires a verified recipient address. The standalone owner account
has no verified email address, so report notices are unavailable. Open the
successful run and download its PDF to share it yourself.

## Set up recurring reports

Start with a published report. The local app handles scheduling while it is running.

1. Open **Inputs** and create a collection with an explicit CSV/XLSX format and
   required columns. XLSX policies also need an exact worksheet/header selection.
2. Upload a matching file, wait for validation, and choose **Add validated file to
   collection**. Enrollment requires this separate action after upload.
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

Open **Connectors → Operation catalog** to browse 96 versioned operations across
20 providers, including database operations, outgoing webhooks and HTTPS APIs. Each entry
describes its exact inputs, default results, permissions, pagination and limits.
**CONTRACT** entries cannot execute; **AVAILABLE** means the implementation
exists. It can appear while the feature is disabled and does not establish that
the broker, optional driver or provider account is configured or live verified.

After your operator configures an account policy, use **Account grants** to
name it, select **Configured policy**, and choose **Create draft account grant**.
For an OAuth account, choose **Sign in with provider**. Review the exact account
scope, check the review box, then choose **Activate account grant**. Credentials
stay in a separate broker; never paste them into a workflow, prompt or function.

In the guided builder, choose **Open graph editor** to save the draft and open
the full operation picker. Add a **Connection Node** in the graph editor.
Choose an operation in **Connector**, select the
**Approved account** and choose **Apply connection**. The editor checks the
schemas and can generate an Action to adapt mismatched data. Use **Connector
schemas and options** to inspect or edit the declared arguments and result.
Connection, Action and AI Nodes can run on either side of branches and merges
in JSON workflows. Validate, save, publish and run as usual.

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

Select the **Notifications** bell in the upper-right header to open your inbox.
The badge counts unread notices among the latest 100 from the past 30 days.
Mark a notice as read to acknowledge it. Open the related
operation to investigate or resolve it. Feature controls
and navigation depend on your permissions and the operator's configuration.
Open **Workspace tools → Workspace deletion** as the owner to review a deletion request.
The [workspace-erasure runbook](operations/workspace-erasure.md) covers the request and recovery process.
