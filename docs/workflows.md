# Working with workflows

Use this guide after [installing and opening the app](../README.md#install-and-start).

## Create a workflow

Choose **Start blank workflow** in the library or **Edit** on an existing
workflow. Both open the graph editor. Choose a node under **Available steps**.
Use **Save draft** at any point. The first save assigns `No Name - <count>` if
the name is blank.

For a new workflow, expand **Test workflow** and choose **Run preview** with
typed inputs. The result appears in the builder. Follow **Open preview details
in a new tab** to see step results and which branch routes were skipped. Use
**Save draft** when you want to add the workflow to the library. Unsaved
edits live in the current builder tab. In a saved workflow, use **Run draft
preview** for the saved version or **Test workflow** for current canvas edits.
Previews can run Python before source approval and allow read-only connector
operations. Approve Python source before publishing a fixed version.

Select a node on the canvas to open its setup. Use Tab to focus a node and
Enter to select it. Drag nodes to arrange the canvas and connect compatible
ports. Canvas controls provide zoom and **Fit View**. On desktop, use
**Hide sidebar** to widen the canvas. Choose **Full screen** to expand the
canvas and **Exit full screen** to return.

### Author a workflow or step with AI

[Configure an AI provider](../README.md#configure-ai-assistance) in **Settings**.
Expand **Describe a workflow or step** under **AI activity**. For an existing
workflow, save edits before generating a proposal.
Choose **Entire workflow** for a new graph or changes across several steps.
Choose **Add after a step** and select a step and route to insert one node.
Choose **Edit a step** to revise an existing node's settings or input binding.

Enter your instructions and choose **Generate proposal**. If the planner needs
a decision about the workflow, answer its questions and choose **Submit answers**.
The planner retries invalid proposals automatically. If it cannot build a
valid proposal, choose **Generate proposal** to try again.
Review the suggested steps and routes, then choose **Use proposal** for a new
workflow or **Apply to draft** for a saved one. If the workflow changes during
generation, generate a fresh proposal.

The planner uses the node types enabled in the installation. Use **Entire
workflow** to add a condition together with new routes. To join existing routes,
choose **Add after a step**, select the last step on one route, and describe
which paths should rejoin. A proposal can save plain-language requirements for
an Action. When these requirements change, generate and review the Action code
again before publishing. Select an approved account for new Connection Nodes.
AI Nodes require a configured runtime model.

The planner receives your instructions and the workflow's step names, routes,
routing rules, and schemas. It may also receive the selected step's
instructions when editing an Action or AI Node. Existing Python source and
connector credentials stay out of the request. **Use proposal** updates the
canvas so you can test it before saving. **Apply to draft** updates the saved
draft. Preview, publication, and external write approval each use their own controls.

### Use the guided editor

An existing linear draft created in the guided builder offers **Open guided
editor**. There, **Action chatbot** gathers requirements, **Generate code**
opens **Review Action**, and **Test Action (optional)** tests the generated
function. Choose **Save node** to approve it. **Run Workflow** previews the saved
draft and **Save and publish** creates a fixed version.

## Map fields

Connect steps on the canvas as usual. Compatible values pass directly between
steps. When the following step needs a smaller record and the matching fields
have the same names and compatible types, the canvas adds a **Map Fields** step
automatically. If a required field is missing or incompatible, check the
connection before running.

You can also add **Map Fields** from **Available steps**. It picks up the
connected input and passes it through by default. To keep or rename specific
fields, open **Field mapping**, choose **Add field**, and select an input field
and output name. Valid changes update the draft immediately. Choose **Use
automatic mapping** to pass the input through again. Selected fields retain
their original types. An optional field appears only when the input includes it.
You can also describe
the selection or renaming under **AI activity**.

## Parallel paths and joins

1. In the graph editor, choose **Enable parallel paths** under **Connect steps**.
2. Connect one step's output to each independent path's first step. Paths
   become ready together after that step succeeds. Set **Parallel steps per run**
   to any value from one to eight. Actual concurrency uses the available
   runtime worker slots.
3. Add a **Join**, then connect the end of each path to it. In **Run when**,
   select **All upstream steps succeed** or **All upstream steps finish**.
   Continue from the Join or select it as the **Result step**.
4. Save the draft, preview through the Join, and publish when ready. A preview
   through the Join includes all its prerequisites. Published parallel
   workflows also support JSON timers and webhooks in installations that
   enable them.

**All upstream steps succeed** skips the Join when any incoming path fails or
is skipped. **All upstream steps finish** collects the outcome of every
incoming path and runs when at least one path participated. If a step fails,
independent paths and eligible joins can still finish. The run keeps its
failure status and saves any workflow result it could resolve.

The Join returns a `results` array under `/value`. Each item records the
upstream step's `node_id` and `state`. Successful items include
`output_json`, a JSON string containing the step's complete output envelope.
An Action can decode it with `json.loads`. When available, failed or blocked
items carry an `error_code`. Results follow incoming connection order.

The run page identifies upstream steps a pending Join is waiting for. **Attempts
for safe steps** controls retries for Map Fields and built-in control steps.
Actions, AI Nodes, and connectors still get one attempt. Connector authorization
failures and uncertain external writes can stop the run immediately. Parallel
runs recover expired worker leases through the retry policy. Manual checkpoint
resume applies to linear and exclusive-branch workflows.

Use **Entire workflow** under **Describe a workflow or step** to request a
parallel graph. To change a Join's rule, select it under **Edit a step**.

## Author a workflow in Python

In a Python file you trust, define a `workflow` using
`conceptflowai.sdk.Workflow`. Supply a stable project key and a typed workflow
input schema. The first step receives the workflow input. Each subsequent step
receives the previous step's result by default. To create parallel paths,
give two steps the same `after` step ID, then call
`join("collect", after=["left", "right"])` with the IDs of their end steps.
Use `parallel(max_steps=4, max_attempts=1)` to configure the parallel profile
and `result(step_id)` to select the workflow's result.

```python
from conceptflowai.sdk import Workflow

workflow = Workflow(
    "my-project/my-workflow",
    name="My workflow",
    input_schema={
        "type": "object",
        "properties": {"label": {"type": "string"}},
        "required": ["label"],
        "additionalProperties": False,
    },
).map_fields("rename", fields={"name": "label"})
```

`map_fields` maps output names to input names. Omit `fields` to pass through
the whole value. Use `action` with a self-contained Python `source` and an
explicit `output_schema` for custom logic. Each Action needs source review
before publication.

Run `conceptflowai workflow compile workflow.py > workflow.json` to execute your
local authoring file and write the canonical graph. Run
`conceptflowai workflow validate workflow.json` to inspect graph diagnostics.
Both commands run without starting the app. Validation checks the graph and its
execution rules. Publication, installed dependencies, Python source review, and
running workflows use the application.

## AI Nodes

[Configure an AI Node model](../README.md#configure-ai-nodes) to enable **AI Node**. In a blank workflow the builder creates a required `text` input. When
you add the node after another step, it uses that step’s declared JSON output.
The result is a string available to later nodes or as the workflow’s
`result`. AI Nodes can share a JSON workflow with Actions and
connectors.

Enter up to 4,000 characters of instructions. Each run sends the bound JSON
value and instructions to the pinned model endpoint. The runtime
allows up to 24 KiB of serialized input within the provider request’s total
size limit. Each node has a 60-second ceiling and makes one request with up to
1,024 output tokens. AI Nodes are available in previews and published runs.
Export and duplication of workflows containing AI Nodes require portable model
policies and are currently unavailable.

For split-service deployments, set the same `AI_NODE_MODEL` and `AI_NODE_ROUTE`
for the API, runtime worker, and any planning or scheduler workers you use.
`AI_NODE_ROUTE` is JSON containing the provider ID, protocol profile, endpoint,
and allowed origins. For example, an Anthropic Messages configuration uses
the following values.

```dotenv
AI_NODE_MODEL=claude-haiku-5-5
AI_NODE_ROUTE='{"id":"anthropic","profile":"anthropic_messages","endpoint":"https://api.anthropic.com/v1/messages","allowed_origins":["https://api.anthropic.com"]}'
```

Set `reported_model` in the route if the provider returns a different exact
model ID. A route can also set `reasoning_effort` for Responses profiles or
`allow_local_http` for a loopback endpoint. Omitting `AI_NODE_ROUTE` uses the
default OpenAI Responses route and requires a dated OpenAI model ID.

Put `AI_NODE_API_KEY` in the runtime worker's private environment. A loopback
Ollama server can use an installed model without a key. Apply
`PLANNING_EXTERNAL_PROCESSING_ALLOWED` and `PLANNING_EXTERNAL_WORKSPACE_DENYLIST`
consistently to the API and runtime worker. Those controls apply to external
endpoints. Use a locally installed Ollama model for local inference.

## Edit a workflow in the graph editor

Choose **Edit** on a library card to open the saved draft directly in the graph editor.

The editor appends new nodes in sequence until you add a branching node.
To change connections manually, drag between compatible handles or select **From step** and **To
step**, then choose **Connect**. Choose steps from **Available steps**. Action, Connection and AI
steps require their corresponding deployment capability.

**Save draft** preserves settings and node positions, including incomplete work.
The **Publication checks** section lists issues to resolve before publication, such as a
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
is present, including when its value is `null`. Valid edits update the draft
immediately. If an edit is incomplete, fix the value shown at the node or
choose **Discard invalid edit** to restore its last valid setting.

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

Connect each case and the **Default** route after entering the match values. The
node selects one matching case or takes **Default** when no case matches. To
remove a case, disconnect its route first.

### Merge Nodes

Add a **Merge Node** after building the routes. Under **Branch to merge**,
choose the Conditional or Multi-Conditions Node if more than one is available.
The Merge selects the only available branch automatically.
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
3. When you want to publish the changes, resolve any issues under **Publication checks**
   and choose **Publish saved draft**. Earlier revisions and their runs retain
   the workflow definition they used.

Workspace owners, admins and builders can edit active workflows, including ones
that already have a published version. Operators and viewers have read-only
access to the draft. For an archived workflow, an owner, admin or builder can
choose **Archived** in the library and **Open**. In the editor,
choose **Restore workflow** in **Workflow details** before editing.

## Create a Python function workflow

In graph workflows, Action Nodes run Python in isolation. To generate and review one:

1. Add an **Action Node**, enter its **Requirements** and choose **Generate
   function**. Add further Actions for each transformation. The editor passes
   the preceding step’s JSON output into each new Action.
2. Edit **Python code** in the Action and choose **Review with AI** for a new
   workflow or **Review & save with AI** for a saved one. If AI suggests
   corrections, inspect them and choose **Use reviewed code** or
   **Save reviewed code**. Use `main(**kwargs)` for named object fields or
   `main(inputs)` for the whole value. Return a JSON-compatible value.
3. Choose **Schemas, approval & testing** to see the declared schemas and
   source. Open **Test this Action**, enter an input and choose **Test function**.
   The test runs the current Python code in isolation and validates the result.
   Valid schema edits in the inspector are used by both the Action test and
   the whole workflow preview.
4. When you want to publish, expand **Review source for publication**, select
   the review checkbox, and choose **Approve reviewed source**. This records
   approval in the current draft. Editing or regenerating the code clears approval.
5. Review **Publication checks**, choose the **Result step** and **Download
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

Resolve **Publication checks** issues and approve the exact source before
publishing. Draft generation does not publish or run the workflow.

Action generation sends requirements, saved Action schemas and declared schemas
of connected values, including schema enums and constants. When you choose
**Review & save with AI**, the app sends the edited source and its two declared
schemas to the configured model. Keep credentials out of code sent for review.
AI review accepts up to 16 KiB of source. The review keeps the schemas fixed and
checks formatting, syntax, the `main` signature and likely runtime issues. The
server compiles the response and verifies the signature before it can be saved
with an updated Action name.
**Test function** runs the current Action code with inputs you supply.

Use **Settings** to change the model or external-processing permission.

## Validate before running

Publication validation checks the graph, bindings, node settings, input/output schemas,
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

## Save, publish and run

For workflows in the graph editor, use the steps below. The guided builder uses
[Run Workflow and Save and publish](#create-a-workflow).

In the canvas, apply your step settings, then choose **Save draft**. Review
**Publication checks** and resolve any issues before choosing **Publish saved
draft**. Publication creates a fixed revision that you can run repeatedly.
Choose **Open workflow and runs** to run the current published version.

- **Typed inputs.** Fill in the form for that revision. Choose **Validate before
  Run**, then **Run validated version**. The **Workflow result** section shows
  the selected result.
The run page shows step states and attempts. **Cancel run** requests
cancellation and preserves completed steps in history.

To revisit a run, open **Run history** and select its workflow. The picker lists
up to 100 workflows and shows up to 100 runs for the selected workflow. You can
also return to a specific run using its saved URL while signed in.

**Save → publish → run** are separate actions. Saved edits do not change published
revisions or start work. Moving a node changes layout, not execution order.
Schedules retain their exact revision; to use a new one, create and activate a
new schedule, then pause the old one.

Saved drafts survive reloads. A conflicting edit from another tab requires
**Reload saved draft** and review before replacing local changes. Keep the terminal running
`conceptflowai start` open while using the app.

### Run through a step

Open **Test workflow** on the canvas or **Run draft preview** for a saved
draft. Under **Preview scope**, choose
**Run through** followed by the step name. Supply the workflow's typed inputs,
then choose **Run through step**. The preview starts at the workflow entry,
executes the steps needed to reach the selected step, and shows its value as
the result in the run inspector. Steps beyond the selection can be unfinished.

Choose an Action, AI Node, Connection Node, Map Fields, Merge Node, or Join.
In an exclusive-branch workflow, choose a step before the branch, its matching
Merge, or a step after that Merge. The supplied inputs determine which route
runs. Connector reads use approved account grants, and a connector write anywhere
in the selected scope blocks the preview.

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
validated run.

Operators can use `POST /api/v1/runs/{run_id}/resume` with the source run’s exact
`If-Match` ETag, an `Idempotency-Key`, and the usual session and CSRF headers.
The response identifies the continuation in `Location`.

## Reuse a workflow

The library defaults to **Active** workflows. Choose **Draft**, **Published**,
**Archived** or **All** to change the server-side filter, then load more as needed.
Search matches already loaded workflows. Cards show ownership, **Your last run**
and **Your active schedules**; the summaries contain your records only.

ConceptFlowAI starts with an empty workflow library. Use **Start blank workflow**
to create your own graph, or **Import workflow** to reuse a compatible definition.
Installations with a curated catalog also show **Browse templates**. Review an
exact version there before creating an editable draft.

To reuse a supported definition, export it as portable JSON. Use **Import workflow**
to preview it, enter a new name and choose **Import as draft**.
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

Add a **Connection Node** in the graph editor to open the operation picker.
Choose an operation in **Connector**, select the
**Approved account**. Both choices update the draft immediately. If connected
schemas are incompatible, use **Match connected schemas** to insert a mapping
or generate an Action to adapt the data. Use **Connector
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
