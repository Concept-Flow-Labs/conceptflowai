# ConceptFLowAI

Design reusable workflows on a visual canvas. Add and connect installed steps,
configure their inputs, save drafts, publish reviewed versions and inspect each
execution. Optional AI assistance can propose a workflow or generate a Python
function for you to review.

**Current release: tested local development/test candidate.** Run it on your own
computer with one `conceptflowai` command after installing the Python
wheel. Docker, Node, Redis, Keycloak and S3 are not required for standalone use.
Hosted production deployment is not available yet.
The installed profiles handle CSV/XLSX reports and, when enabled, typed JSON inputs
through reviewed Python functions. AI assistance, authenticated webhooks, timers,
reviewed email and read-only IMAP intake are optional services.

Start here:

- [Install and start the app](#local-setup) · [Sign in](#local-sign-in)
- [Create a workflow](#create-a-workflow-graphically) · [Save, publish and run](#save-publish-and-run)
- [Python functions and typed inputs](#create-a-python-function-workflow) · [Validation](#validate-before-running)
- [Data and calculations](#calculations-and-data-rules) · [Library and reuse](#reuse-a-workflow)
- [AI assistance](#use-ai-assistance) · [Email](#send-a-report-by-email)
- [Recurring execution](#set-up-recurring-reports) · [Mailbox inputs](#connect-a-mailbox)
- [Webhooks and JSON timers](#start-from-a-webhook-or-json-timer)
- [Troubleshooting](#troubleshooting) · [Operator configuration](#operator-and-developer-reference)
- [Release profile](docs/operations/local-release.md) · [Architecture](docs/adr/0001-foundation.md)

### What can you use today?

| Capability          | Current scope                                                                               |
| ------------------- | ------------------------------------------------------------------------------------------- |
| Visual editor       | Add, configure and connect installed steps; keyboard alternatives and compact mobile views  |
| Versioned workflows | Persistent drafts, validation, immutable publication and private run inspection             |
| Table processing    | CSV or one XLSX worksheet; text/decimal row filters and exact calculations                  |
| Results             | Private PDF downloads with bounded retention, or JSON results for function workflows        |
| Python functions    | Separate linear JSON workflow, declared schemas, source review and isolated execution       |
| Typed inputs        | Manual form fields from your workflow schema; no uploaded file required                     |
| Validation          | Graph/configuration/schema checks, explicit function tests and published-input preflight    |
| Library             | State filters, versioned templates and archive/restore; portable reuse for eligible reports |
| AI assistance       | Operator-configured provider/model policies and reviewed proposals                          |
| Email               | Reviewed, link-only notices to your own verified address                                    |
| Recurring execution | A fresh eligible input file for each activated schedule occurrence                          |
| Webhooks and timers | Authenticated incoming JSON or an activated recurrence with explicitly saved JSON inputs    |
| Mailbox inputs      | Read-only IMAP attachments from an approved account/folder                                  |
| Workflow connectors | Versioned catalog: 80 scoped cloud/API/database operations, typed results and reviewed writes |

Branches, loops, mixing JSON functions/connectors with file-report nodes, and
date/time table filtering remain future work. Python functions
have no network, host-file or credential access. Optional adapters have contract tests;
each real provider account/model still needs verification. Current acceptance
limits and remaining gates are described in the [local release profile](docs/operations/local-release.md).

### Useful terms

| Term               | Meaning                                                                 |
| ------------------ | ----------------------------------------------------------------------- |
| Workflow           | Reusable instructions made of connected steps (also called nodes)       |
| Draft              | Your editable saved instructions; incomplete drafts are allowed         |
| Published revision | A fixed, checked version that can run; later edits do not change it     |
| Run                | One execution of a published revision with particular inputs            |
| Artifact           | An uploaded file or generated result, private to its authorized user    |
| Template           | A versioned starting definition that creates a new unpublished workflow |
| Input collection   | A queue of explicitly enrolled files for recurring execution            |
| Connection         | Your reviewed permission to use an operator-approved external account   |

## Create a workflow graphically

[Start the app and sign in](#local-setup) first. Choose **Start blank workflow** in the library, name it, then add steps from the
palette. For a file report, the installed steps support this linear execution path:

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
then **Open report and runs** to upload a private input and run the revision.
XLSX runs must match the published worksheet/header selection.

Keyboard users can use the step list, connection selectors and move buttons.
On smaller screens, switch between **Canvas**, **Step list** and **Step settings**.
On desktop, the settings panel scrolls independently.

## Create a Python function workflow

The standalone launcher enables Python after its native confinement probe passes.
For the server profile, ask your operator to [enable the isolated Python profile](#enable-isolated-python-functions).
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
   An approved standard-library subset is available. Standalone uses a native
   execution environment; the server profile uses a reviewed runner image. Neither
   network access nor application secrets are supplied.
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

Configure [AI assistance](#optional-service-configuration) as well as the Python
profile. Apply and save the function's schemas first. Under **Describe this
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

After [starting the app](#local-setup), open <http://localhost:8000/app/> and choose
**Sign in to your workspace**. In **Workflow library**, choose **Start blank
workflow**, enter its name and choose **Create workflow**. Use the editor above
to configure and connect the installed steps.

1. Choose **Apply step settings**, then **Save draft**. Review validation issues;
   an incomplete draft can be saved but cannot be published.
2. Choose **Publish saved draft** after validation passes. Publication creates a
   fixed revision; it does not execute it.
3. Choose **Open report and runs**. Select a private input with **Select a CSV or
   XLSX file**, wait for **File validated**, and inspect the preview. Its format
   and worksheet/header must match the published reader.
4. Choose **Run report**. Inspect run/step states and attempts. On success, inspect
   computed metrics and choose **Download PDF**. **Cancel run** requests
   cancellation; completed steps remain in history.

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
on demand, and artifacts expire (seven days by default). Keep the API, web server,
validation worker and runtime worker running during use.

## Calculations and data rules

Use exact source column names, including their case. CSV uses UTF-8, commas and a
first-row header. XLSX uses `.xlsx`, one exact worksheet and a physical header row
from 1–20. Select the sheet/header and inspect the preview before publishing.
Formulas (including cached results), error cells, macros and active workbook
content are rejected; use a workbook containing stored values. `.xls` and `.xlsm`
are not supported. See [file details](#files-versions-and-api-contracts) for bounds.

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
[AI configuration and provider coverage](#optional-service-configuration).

## Send a report by email

When email is configured and your account address is verified, open a successful
PDF run and choose **Send report · review message**. Review the exact sender, your recipient
address, subject, message and application link, then approve it explicitly.
Where available, a separately reviewed standing authorization can cover a bounded
number of future notices for one specific published revision and sender.

This sends a link-only notice to your own verified address, not a PDF attachment
or a message to arbitrary recipients. The recipient still needs normal application
authorization. Email status is separate from run status: **Accepted** means the
provider accepted submission, not that it reached an inbox. **Outcome unknown**
requires investigation; it is not automatically resent. The supplied checkout has
no real sender configured. See [email setup and supported adapters](#optional-service-configuration).

## Set up recurring reports

This requires operator-enabled scheduling and its worker. First make a working,
published report, then:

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
automatically email their output. See [scheduler setup](#optional-service-configuration).

## Start from a webhook or JSON timer

This requires a published [Python function workflow](#create-a-python-function-workflow)
and operator-enabled JSON triggers. Open its workflow page and find **Webhook and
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
body with that key conflicts. A successful response admits a run, whose execution
still requires the runtime worker. A browser session does not substitute for the
bearer token. Never place the token in a URL, source repository or logs. It cannot
be retrieved later; if lost, use **Revoke… → Revoke permanently** and create a new
trigger. **Pause** stops admissions while preserving the token for a later review.

For recurrence, choose **Schedule with fixed JSON inputs**, configure its interval
or daily/weekly/monthly rule and IANA timezone, and enter the values under **Saved
inputs for every occurrence**. **Use current manual inputs** copies the values
currently entered above. Choose **Create paused trigger**, inspect **Preview next
occurrences**, review its saved inputs and activate it separately. These values are
reused deliberately for every occurrence; file-report schedules continue to require
a fresh enrolled file. Both API and scheduler worker must enable JSON timers.

Inspect the trigger's next occurrence and safe attention code. Missed occurrences
beyond the allowed grace period and occurrences overlapping an active workflow
run are skipped rather than replayed as an unbounded backlog.
Archive pauses triggers and blocks new admissions; accepted runs can finish.
Restore leaves triggers paused. Revocation is permanent; to change a revision,
schema, timer inputs or recurrence, create and review a replacement trigger.

## Connect a mailbox

When enabled, **Connections** lets you review a grant for an operator-approved
IMAP account and folder. Review the exact account, folder, file format and
collection before activating it. Importing messages that already exist requires
separate consent. Request a manual import, or explicitly review and enable a
polling interval if offered.

CSV/XLSX attachments go through the same private validation before collection
enrollment. Source receipts deduplicate imports across reconnects. Inspect import
history before a linked manual retry; pause or permanently revoke the grant when
it is no longer needed. The adapter uses TLS and does not change/delete mailbox
messages or send mail. No real mailbox is configured in the supplied checkout.
Cloud/API/database workflow accounts use the separate **Connectors** page;
see [workflow connectors](#connect-workflows-to-external-services) and
[connection setup](#optional-service-configuration).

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

The optional connector service defaults to disabled. No live cloud account is
preconfigured, and deterministic adapter tests do not establish provider consent
or real-account behavior. See the [complete adapter capability guide](docs/connectors.md)
for all operations, provider-specific limits, exact policy/OAuth configuration,
optional database drivers, operator setup and troubleshooting.

## Usage and notifications

**Usage** shows the workspace's configured quotas and reservations. AI reservations
can conservatively remain charged when dispatched usage is unknown; the ledger
is admission accounting, not a provider invoice. Daily limits use UTC. Review the
provider policy and current budget before testing live calls; do not reset the
ledger to bypass a limit.

**Notifications** shows your private failure/attention notices. Feature controls
and navigation depend on your permissions and the operator's configuration.
Workspace membership does not grant access to someone else's source files or run
data. Owner deletion and operator recovery have their own reviewed process; see
the [workspace-erasure runbook](docs/operations/workspace-erasure.md).

## Troubleshooting

| What you see                            | What to check                                                                                                                               |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| Browser cannot open the app             | Standalone: keep its terminal open, run `conceptflowai status` and use the printed URL. Server profile: start the dependencies, API and web proxy. |
| Sign-in fails or loops                  | Standalone: use username `admin` and password `admin` for a new installation; `conceptflowai login` shows this installation's credentials. Use `localhost` consistently; see [local sign-in](#local-sign-in). |
| File stays pending/validating           | Check standalone status and its private `logs/artifact.log`; server operators should keep `make artifact-worker` running. |
| File is rejected                        | Check UTF-8 CSV headers/row widths or XLSX worksheet/header and stored values; inspect the safe validation error                            |
| Run report is unavailable               | Save and publish a valid draft, select a validated matching file, and check that the workflow is active and its installed code is available |
| Run stays queued                        | Check standalone status and `logs/runtime.log`; server operators should keep `make runtime-worker` running. Accepted work is durable. |
| Python test/preflight cannot run        | Standalone: check the native confinement result at startup; `--python required` fails if unavailable. Server: check the separate broker and matching image/socket. |
| Function cannot publish                 | Fix schema/binding/source issues, approve the exact source, apply settings and save; generation never grants approval                       |
| Python output is rejected               | Return only bounded JSON matching the declared output schema; use strings for exact large integers and decimals                             |
| Webhook is unauthorized or paused       | Use its bearer token, activate the reviewed trigger, and check owner/workflow state; a session cookie does not authorize a hook             |
| Wrong sheet or missing column           | Choose the exact XLSX worksheet/header and case-sensitive column names, then save/publish the changed draft                                 |
| Filter returns no report                | Check predicates and source values; zero matches lead to `TABLE_EMPTY`, so no PDF is created                                                |
| Decimal calculation fails               | Remove currency symbols/separators/exponents; fix blank/malformed metric cells and review exact-average limits                              |
| Schedule does not run                   | Save and explicitly activate it, run its worker, enroll a fresh compatible file, and review pause/attention state and timezone              |
| AI, email or Connections is unavailable | The operator must enable/configure that service and its worker; a key alone does not enable it                                              |
| Download is expired                     | Links are short-lived: open the run for a new link while the artifact is retained; expired source files must be uploaded again              |
| Quota prevents a request                | Check Usage and the UTC-day budget; uncertain provider usage can retain its reservation                                                     |
| A save conflicts with another tab       | Review local edits, then use Reload saved draft and reconcile before publishing                                                             |

For worker recovery, uncertain external outcomes and paired database/object-store
restore, use the [local operations runbook](docs/operations/local-operations.md).
Never replace existing credentials or delete Docker volumes to resume an installation.

## Local setup

The native standalone profile installs as a Python application. Use **Python 3.13**
and a virtual environment on macOS or Linux. Native runtime acceptance is currently
verified on macOS; Linux additionally needs a working `bubblewrap` executable for
Python function confinement. Windows native standalone is not supported.

Install a built release wheel, then launch:

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install /path/to/conceptflowai-0.1.0-py3-none-any.whl
conceptflowai
```

Open the printed `http://localhost:8000/app/` URL. First startup creates the private
data directory `~/.conceptflowai`, initializes its database and starts the app and
workers. Sign in with **username `admin`** and **password `admin`**. Leave
the terminal running; Ctrl+C stops the application and retains your data. Run the
same command later to resume your saved workflows, publications, runs and files.

**Distribution status:** this repository does not yet provide a verified PyPI
release. Install the locally built wheel for now; `pip install conceptflowai`
becomes the equivalent install command after publication. No package upload is
performed by the setup commands. A wheel includes the complete browser app,
contracts and migrations; installing it needs neither a Git checkout nor a
JavaScript build tool. The pinned native PostgreSQL dependency supplies the
database executable during Python package installation.

Useful commands:

```sh
conceptflowai status
conceptflowai login                 # show this installation's username and password
conceptflowai config                # print the private configuration file path
conceptflowai stop                  # stop this owned installation from another terminal
conceptflowai doctor
conceptflowai --port 8080 --no-browser
conceptflowai --home "$HOME/my-workflows" --port 0 --no-browser
conceptflowai --python required     # require native confinement to pass
```

When replacing an earlier local wheel with the same version, activate its virtual
environment and reinstall the application:

```sh
python -m pip install --force-reinstall --no-deps /path/to/conceptflowai-0.1.0-py3-none-any.whl
```

The explicit `conceptflowai standalone` command remains an equivalent launch
alias. Use the same `--home` with every command for a custom installation.
`--port 0` selects an available port and prints its URL. Existing directories must be owned
by you, private (0700), and either empty or initialized by this launcher. The
launcher refuses an occupied port or a conflicting running installation. It never
adopts another PostgreSQL cluster or changes the existing server profile's data.
Run it as your ordinary user, without `sudo`.

Existing installations retain their saved password when resumed; use username
`admin` and run `conceptflowai login` to display that installation's credentials.
The default app sign-in is separate from the generated database passwords and
storage keys, which remain private and unique to the installation.

### Configure standalone services

Core report processing, private files, scheduling, connector catalog and JSON
triggers start automatically. Python functions start only when the native
confinement probe succeeds; `--python disabled` explicitly leaves them unavailable.
AI, outgoing email and IMAP intake stay disabled until configured. They are not
activated by discovering an API key elsewhere on your computer.

`conceptflowai config` identifies the one private `config.json` to edit. It has
`api`, `planning`, `delivery`, `connections` and `connectors` sections, plus the
required `format` marker. Standalone setup does not need `make env-init` or any
repository `.env` file. The environment examples linked below are references for
setting names and provider policies; configure their values in `config.json`
using lower-case setting names. For example, to enable AI with an explicit
provider configuration:

```json
{
  "format": "conceptflowai-native-config-v1",
  "api": {},
  "planning": {
    "planning_enabled": true,
    "planning_providers": []
  },
  "delivery": {},
  "connections": {},
  "connectors": {}
}
```

Fill `planning_providers` with a reviewed provider/model policy from
[AI configuration](infra/env/planning.env.example), including its key, or set
`openai_api_key` inside `planning` to use the existing OpenAI default policy.
An empty provider list enables no external provider by itself. Configure explicit
models, endpoints and budgets for your account; contract-tested adapters do not
establish live account access. Use the [email](infra/env/delivery.env.example),
[IMAP](infra/env/connections.env.example) and
[connector](infra/env/connectors.env.example) examples for their service sections.
For IMAP and connector policy `owner_user_id`/`workspace_id`, `"local"` selects this
installation's owner/workspace. A configured connector still needs the normal
in-app connection grant and explicit approval before a create/update action.

Stop and restart standalone after editing. Keep `config.json` private (0600).
Shared file/table limits set in `api` are applied consistently to the scanner,
runtime and optional IMAP worker.
The launcher validates the settings, creates separate private worker profiles,
and supplies real provider credentials only to the matching worker. The API gets
masked policy metadata. Database passwords, storage keys, paths and broker pins
are managed automatically and cannot be overridden in this user file. Standalone
reads neither the checkout's `.env` files nor ambient provider settings. Do not
edit generated `installation.json`, `profiles/` or database files.

The complete installation directory contains credentials and user data. Preserve
it when resuming; a backup must cover the stopped database and private object files
together. Files and outputs still follow the configured retention periods. This
single-owner local profile does not provide a verified email address, so reviewed
email delivery remains unavailable until a verified identity is provided by the
server profile. Native Python has no network, credential or host-data access, but
its resource monitors differ from Docker cgroups. See
[the native architecture and limits](docs/adr/0014-native-standalone.md).

### Build a wheel from this repository

Contributors need Python 3.13, the pinned Node 22/pnpm and uv tools. From the
repository root, without starting Docker or creating environment files:

```sh
make bootstrap
make package
```

`make package` builds the browser assets and writes the wheel and source archive
to ignored `dist/`. The source archive includes the compiled frontend and can
rebuild a wheel without Node. A direct wheel build from a fresh checkout must
first build the frontend; packaging rejects missing/incomplete assets. Install
the resulting wheel in a separate virtual environment as shown above.

## Server and developer setup

This existing profile runs independently managed services and is useful for
server integration work, Keycloak identities and the Docker Python runner.
Install Git and a terminal/build environment (`make`), then the prerequisites below.
Commands use a macOS/Linux-style shell; on Windows use a supported development
shell such as WSL. These commands are not needed for standalone use.

Prerequisites: Python 3.13, Node 22 (the tested version is in `.node-version`),
pnpm 10.11.0, uv 0.9.11, and Docker with Compose. Install
[uv](https://docs.astral.sh/uv/getting-started/installation/) and
[pnpm](https://pnpm.io/installation) using their official instructions.
Dependencies are pinned in `uv.lock` and `pnpm-lock.yaml`.

Clone the repository and open its directory (all commands below run there):

```sh
git clone https://github.com/shubhamdipt/conceptflowai.git
cd conceptflowai
```

Start Docker before proceeding. The following commands are for a **fresh disposable database** and new local
environment files. `make db-roles` runs the complete role script, including
credential changes for existing development principals; it is not a resume step.

```sh
make bootstrap
make env-init
make dev-up
make objectstore-up
make db-roles
make migrate
make identity-up
```

For an existing checkout, preserve your local environment files and add missing
settings from the corresponding templates in `infra/env/`. `make env-init`
creates only missing core files; existing files are preserved without merging
or replacing their values. In particular, `.env` needs
`REPORT_NODES_ENABLED=true`; `.env.runtime` needs that flag and the separate
`OBJECT_STORE_RUNTIME_ACCESS_KEY`/`OBJECT_STORE_RUNTIME_SECRET_KEY` storage
identity. Both examples define `RUN_ARTIFACT_MAX_BYTES=104857600`. Inspect the
current schema and pending migrations before running `make migrate` with the
separate migration principal. Review any missing role grants or storage policies
as a scoped change; preserve existing credentials and bucket data. Do not rerun
the broad `make db-roles` script on an existing database or replace API credentials
with worker credentials. Optional worker setup remains separate from enabling a
feature. See [local operations](docs/operations/local-operations.md) for recovery
and [local release](docs/operations/local-release.md) for principal/migration gates.

Start these four long-running processes in separate terminals, each opened in
the repository directory. Leave them running while you use the app:

```sh
# Terminal 1: API behind the development web proxy
make dev-api API_PORT=8001

# Terminal 2: browser app and same-origin API proxy
make dev-web

# Terminal 3: private upload validation and cleanup
make artifact-worker

# Terminal 4: durable workflow execution
make runtime-worker
```

Open `http://localhost:8000/app/`; API documentation is available directly at
`http://127.0.0.1:8001/docs` during Vite development. The Vite
server proxies `/api` and `/health` to port `8001`; keep both public origins,
Keycloak callbacks and storage CORS set to `http://localhost:8000`.
`make dev-up` starts PostgreSQL, Redis and private
object storage. `make objectstore-up` provisions its private versioned bucket.
`make dev-down` stops those services and Keycloak while retaining their volumes.
To stop the host processes, press Ctrl+C in their terminals. To return later,
restart Docker services and the four processes; preserve your environment files
and existing database, and do not repeat the fresh-database setup. Compose credentials are for disposable local data.
PostgreSQL uses local port `55432` and Redis `56379` to avoid existing services.
The optional Keycloak identity profile uses port `8081`. Keep `.env.migrations`
separate from the API environment; it contains the development migration
principal. The API uses `conceptflowai_app`, which cannot own tables or bypass RLS.
The fresh-database role script establishes the restricted principals; it must not
be used to refresh an existing installation's credentials.
S3 uses port `9000` and its development operator console uses `9001`. Run
`make artifact-worker` in a separate terminal for background file validation and
cleanup. `.env.artifacts` holds the separate worker principal and storage identity;
keep it separate from the API environment. The default setup runs API/worker
processes on the host and dependency services in Docker. `.env.runtime` holds the
separate restricted runtime-worker database and storage identities.

To use built assets instead of the Vite server, stop the two development servers,
run `make build-web`, then `make dev-api` on its default port `8000`. The API
automatically serves `apps/web/dist` at `/app` and keeps `/docs` available on the
same origin; leave both workers running. `WEB_ASSETS_DIRECTORY` can select an
explicit build directory. This is local production-style asset serving, not a
hosted deployment.

### Environment files

These files are for the **server and developer setup** above. The standalone
`conceptflowai` command uses [one private JSON configuration](#configure-standalone-services)
and creates its internal worker profiles automatically. Keep existing server
files when you still use that setup; they are not duplicates of the standalone
configuration, and the launcher does not import or migrate their credentials.

Public templates live together in [infra/env](infra/env/). For the server setup,
`make env-init` creates the four missing core private files with owner-only
permissions (0600). It preserves existing files and their permissions, does not
print values, and starts no service. Run it from the repository root after
`make bootstrap`.

| Private file       | Used by           | Needed for                                                                              |
| ------------------ | ----------------- | --------------------------------------------------------------------------------------- |
| `.env`             | API               | Core application settings, API database/storage identity and optional provider policies |
| `.env.migrations`  | Alembic           | Schema changes using the separate migration principal                                   |
| `.env.artifacts`   | Artifact worker   | Private file validation and cleanup                                                     |
| `.env.runtime`     | Runtime worker    | Published workflow execution                                                            |
| `.env.planning`    | Planning worker   | Optional AI assistance                                                                  |
| `.env.delivery`    | Delivery worker   | Optional reviewed email                                                                 |
| `.env.scheduler`   | Scheduler worker  | Optional recurring admission; generated by `make scheduler-setup`                       |
| `.env.connections` | Connection worker | Optional read-only IMAP intake                                                          |
| `.env.connectors`  | Connector broker  | Optional external account policies, credentials and vault configuration                 |
| `.env.operations`  | Erasure operator  | Separately reviewed local deletion/recovery operations                                  |

These files remain separate because each process has different permissions.
Workers never load the API's `.env`. Do not combine them into a shared file or
copy provider/session secrets into a worker that does not need them. Existing
root filenames and configuration precedence are unchanged: explicit process
environment variables override that process's own file. To customize a limit,
use the matching public template and configuration model; API settings are
listed in [api.env.example](infra/env/api.env.example).

Optional templates contain disabled features or placeholder credentials. Creating
a file does not activate a service. Scheduler setup generates its restricted
password separately and refuses an existing `.env.scheduler`; it is intentionally
excluded from `env-init`. Keep actual environment files private and out of Git.
Restrict existing private files to mode 0600 as well; `env-init` does not repair
their permissions. For the four core server files:

```sh
chmod 600 .env .env.migrations .env.artifacts .env.runtime
```

Apply the same permissions to optional private files you have created. Public
`infra/env/*.env.example` templates contain fixtures and should remain tracked.

## Local sign-in

**Standalone:** run `conceptflowai`, open the printed application URL and choose
**Sign in**. New installations use **username `admin`** and **password `admin`**.
Existing installations retain their saved password and use username `admin`.
`conceptflowai login` displays the username and password (include your custom
`--home` if applicable). There is one local owner identity and workspace per
installation. This identity has no verified
email address; do not use the public server demo password. No Keycloak service is
needed. Sessions use the same opaque cookies, CSRF checks and database revocation
as the server profile, with a process-local login rate limit.

**Server profile:** open `http://localhost:8000/api/v1/auth/login` after starting the API and identity
profile. The synthetic Keycloak account is `demo` with password
`conceptflowai-demo-local`; its verified contact is `demo@example.com`. These are
public development fixtures. The local Keycloak administrator is
`conceptflowai-admin` / `conceptflowai-admin-local`. Never use this realm or its
credentials in a hosted deployment. Startup imports a missing realm; an existing
realm is preserved, so later seed changes require deliberate administration.

First sign-in creates a personal workspace. Accounts map to the verified OIDC
issuer/subject pair, so matching or changed email addresses do not link accounts.
Provider tokens remain inside the exchange and are discarded. The browser holds
an opaque `Secure`, `HttpOnly`, `SameSite=Lax` session cookie; the database stores
its hash. Cookie security stays enabled for local development. Use `localhost`
with a browser supporting the [Secure-cookie localhost exception](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie#secure),
or serve the API over HTTPS with a local certificate. Programmatic cookie clients
should use an HTTPS test origin. All private responses disable caching. Session
state survives API restarts.

For logout, send `X-CSRF-Token` from the session response and an `Origin` equal to
`APP_PUBLIC_ORIGIN`. Deactivation permanently deletes existing sessions; restoring
an account requires a fresh sign-in. Logout revokes the application session; it
does not sign the browser out of Keycloak. Team invitations, role management,
provider back-channel logout, administrator MFA and hosted account policies remain
separate features/gates.

Login and callback requests share a Redis limit of 20 per minute per client
address and application origin. Local launchers disable proxy-header trust so
forged forwarded addresses cannot bypass it. Any future reverse-proxy deployment
must explicitly configure trusted proxies. Uvicorn access logs omit query strings
to keep authorization codes out of logs.

## Operator and developer reference

Only `APP_ENV=development` and `test` are supported. Application/API public
origins must match and use loopback. Keep OIDC callbacks and object-store CORS in
sync with `http://localhost:8000`. In the server profile, configuration comes from private environment
files/environment variables; startup rejects unknown settings and unsupported
origins or limits. [api.env.example](infra/env/api.env.example) documents the API settings.

The API, migration tool and each worker use separate restricted database/storage
principals. Never replace API credentials with worker credentials. Preserve
existing private files and data; adding a flag or key does not provision a role,
apply a migration or activate a service. See the [feature/principal gates](docs/operations/local-release.md#feature-and-principal-gates)
before optional setup or upgrades. The public `infra/env/*.env.example` templates contain
local fixtures; real environment files, credentials and generated outputs remain
ignored. Create private files with restrictive permissions (`umask 077`).

### Optional service configuration

The table and `make` commands below apply to the **server profile**. Standalone
uses [one private JSON configuration](#configure-standalone-services) and starts
its configured optional workers automatically.

| Service          | API/worker flag              | Separate worker configuration                                                                                      | Worker command                         |
| ---------------- | ---------------------------- | ------------------------------------------------------------------------------------------------------------------ | -------------------------------------- |
| AI planning      | `PLANNING_ENABLED=true`      | [planning.env.example](infra/env/planning.env.example) → private `.env.planning`                                   | `make planning-worker`                 |
| Python functions | `PYTHON_NODES_ENABLED=true`  | API/runtime image and socket settings; separate [runner setup](#enable-isolated-python-functions)                  | `make python-sandbox-broker` + runtime |
| JSON triggers    | `JSON_TRIGGERS_ENABLED=true` | API Python profile; scheduler also enables this flag for timers                                                    | API; timer uses scheduler              |
| Reviewed email   | `DELIVERY_ENABLED=true`      | [delivery.env.example](infra/env/delivery.env.example) → private `.env.delivery`                                   | `make delivery-worker`                 |
| Schedules        | `SCHEDULES_ENABLED=true`     | [scheduler.env.example](infra/env/scheduler.env.example); initial setup utility generates private `.env.scheduler` | `make scheduler-worker`                |
| IMAP inputs      | `CONNECTIONS_ENABLED=true`   | [connections.env.example](infra/env/connections.env.example) → private `.env.connections`                          | `make connection-worker`               |
| Workflow connectors | `CONNECTORS_ENABLED=true` | [connectors.env.example](infra/env/connectors.env.example) → private `.env.connectors`; reviewed broker digest/socket | `make connector-broker` |

Create optional private files only for services you intend to configure:

```sh
make env-init ENV_SERVICES=planning
make env-init ENV_SERVICES=delivery
make env-init ENV_SERVICES=connections
```

These commands preserve existing files and leave optional features disabled.
They do not provision accounts, database roles or object-store permissions.
For the separately reviewed erasure operator, `ENV_SERVICES=operations` prepares
its placeholder configuration; it never enables purge. API and worker need
matching reviewed policies/flags, separately provisioned restricted principals
and current migrations. For initial local scheduler credentials, use
`make scheduler-setup`; do not pre-create `.env.scheduler` or use the utility to
replace an existing configuration. Do not rerun broad `make db-roles` on an
existing installation. No real sender or mailbox is preconfigured.

### Enable isolated Python functions

Standalone uses its separately pinned native policy automatically, with no Docker
image or socket. The following setup is for the **server profile**.

This optional profile runs general Python in disposable restricted containers,
through a separately operated broker. It is intended for local development/test;
Docker and the broker are trusted infrastructure. It does not certify safe
multi-tenant hosting of hostile code. The API and runtime process need no Docker
socket access; only the broker holds engine authority. The local socket uses an
owner-only capability file. Processes sharing that OS user are not isolated from
one another.

First review/apply the current migration chain in an isolated fixture, then the
intended local database using its migration principal. JSON triggers require
schema `0018_json_triggers`, existing restricted scheduler and operations helper
roles, and the new grants. This migration adds no new LOGIN credential. Preserve
existing role passwords and use the normal [upgrade review](docs/operations/local-release.md#upgrade-rollback-and-support).

Build the runner separately from the application image and inspect its immutable ID:

```sh
make python-sandbox-build
docker image inspect conceptflowai-python:local-v1 --format '{{.Id}}'
id -u
docker context inspect --format '{{.Endpoints.docker.Host}}'
```

Use that exact `sha256:…` ID, your numeric user ID and the reviewed Unix Docker
endpoint below. Linux commonly uses `unix:///var/run/docker.sock`; Docker Desktop
uses its context's local Unix endpoint. In a separate terminal:

```sh
make python-sandbox-broker \
  SANDBOX_IMAGE_ID=sha256:REPLACE_WITH_REVIEWED_IMAGE_ID \
  SANDBOX_DIRECTORY=/tmp/cfa-python-REPLACE_WITH_UID \
  SANDBOX_DOCKER_HOST=unix:///REPLACE_WITH_LOCAL_DOCKER_SOCKET
```

`make python-sandbox-broker` creates a missing directory with mode 0700, preserves existing
permissions, and starts no API/worker. The broker refuses an unsafe directory,
existing socket/capability file, mutable image tag or ineffective confinement.
Use a short absolute socket path because Unix socket names have platform limits.
The Docker executable is resolved from `DOCKER`; an explicit absolute path can be
supplied with `SANDBOX_DOCKER_BINARY`. The broker does not load application
environment files and clears ambient credentials before invoking Docker.

Add matching settings to the existing private `.env` and `.env.runtime`, preserving
their different credentials:

```dotenv
PYTHON_NODES_ENABLED=true
SANDBOX_IMAGE_DIGEST=sha256:REPLACE_WITH_REVIEWED_IMAGE_ID
SANDBOX_SOCKET_PATH=/tmp/cfa-python-REPLACE_WITH_UID/runner.sock
```

Restart the API/runtime processes after reviewing configuration. To generate
functions, also enable Python and the same image ID in `.env.planning`, keep its
`REPORT_NODES_ENABLED` flag aligned with the API, configure the same planning policy
and start the planning worker. It needs no sandbox socket. Function tests and
preflight require a running broker; saving/reviewing drafts does not execute code.

For webhooks add `JSON_TRIGGERS_ENABLED=true` to `.env`. For JSON timers also set
`SCHEDULES_ENABLED=true` in `.env`; in `.env.scheduler` enable
`SCHEDULES_ENABLED`, `PYTHON_NODES_ENABLED` and `JSON_TRIGGERS_ENABLED`, set the same
`SANDBOX_IMAGE_DIGEST`, and align `REPORT_NODES_ENABLED` with the API. Start
`make scheduler-worker` with its own restricted credentials. It admits work and
gets no broker capability, object-store credentials or provider keys. These flags
do not create or activate any trigger. Keep the broker and runtime worker running
for manual, webhook and timer execution.

The default runner image contains Python's standard library. An operator may
build a reviewed dependency image while preserving the required bootstrap,
entrypoint, nonroot user and permitted environment. No per-run package install or
image pull is allowed; network remains disabled. Approve and pin the new immutable
ID in every participating process, review and republish workflows, then recreate
and activate their triggers. Do not embed credentials in an image. Unrestricted
network, arbitrary host files and runtime dependency installation are outside this
profile; use dedicated connectors for external actions when supported.

Each function has at most 30 seconds, 256 MiB RAM, 16 processes and one CPU. Source is
limited to 64 KiB; input/output JSON to 256 KiB each, depth 32 and 10,000 values. The broker
serializes code containers and checks actual confinement before accepting work.
See [ADR-012](docs/adr/0012-json-python-workflows.md) for the execution, privacy and
trigger boundaries, and the [operations runbook](docs/operations/local-operations.md)
for recovery.

**AI providers.** The operator selects exact models and endpoint origins, not the
browser. Seven tested protocol profiles cover `openai_responses`,
`anthropic_messages`, `gemini_interactions`, `azure_openai_v1`,
`openai_compatible_chat`, `openai_compatible_responses` and `ollama_chat`.
Each model/account requires its own verification. `OPENAI_API_KEY` supports the
default explicit OpenAI policy (`gpt-6-luna`); its presence alone does not enable
planning. There is no implicit provider fallback. Keep keys in private files.

`PLANNING_PROVIDERS` accepts a JSON array in each private API/worker file. This
shape illustrates an explicitly allowed local model; use its exact installed ID:

```json
[
  {
    "id": "ollama",
    "label": "Local model",
    "profile": "ollama_chat",
    "endpoint": "http://localhost:11434/api/chat",
    "allowed_origins": ["http://localhost:11434"],
    "allow_local_http": true,
    "models": [
      { "id": "operator-reviewed-model", "label": "Reviewed local model" }
    ]
  }
]
```

Cloud policies also require `api_key` and the exact reviewed HTTPS origin.
Optional model pricing fields are `input_microusd_per_million`,
`output_microusd_per_million`, `cached_input_microusd_per_million` and
`cache_write_microusd_per_million`. Missing input/output prices mean token-only
accounting, with unknown monetary cost. Review/pin a new
`PLANNING_POLICY_VERSION` when changing policy/prices; current-day policy resets
are rejected. Defaults cap workspace usage at USD 1 / 500,000 tokens per UTC day,
with at most three reserved attempts of USD 0.02 / 40,000 tokens per job, 4,096 output
tokens and 60 seconds per call. Unknown usage conservatively retains allowance.

`make planning-reconcile` recovers expired leases; `make planning-purge` expires
private planning content (default seven days, maximum thirty). Contract tests and
bounded synthetic OpenAI calls do not establish full live model quality. Review
[ADR-007](docs/adr/0007-bounded-planning.md), the [AI evaluation runbook](docs/operations/ai-evaluation.md)
and the current local Usage/budget records before additional live calls. Never reset
the live usage ledger.

**Email providers.** `DELIVERY_PROVIDERS` must identify an exact reviewed endpoint,
account and verified sender. Profiles cover SMTP, Resend, Postmark, SendGrid,
Mailgun, SES v2, Gmail and Microsoft Graph. SMTP requires STARTTLS or implicit TLS
with certificate/hostname validation and supports PLAIN/XOAUTH2. Gmail/Graph
require separately obtained OAuth grants; adapters do not register accounts or
broaden scopes. This placeholder SMTP shape deliberately has an unverified sender:

```json
[
  {
    "id": "smtp",
    "label": "Report mail",
    "profile": "smtp",
    "sender": "reports@example.invalid",
    "sender_verified": false,
    "account_identity": "reviewed-mail-account-v1",
    "smtp_host": "smtp.example.invalid",
    "smtp_port": 587,
    "smtp_allowed_servers": [["smtp.example.invalid", 587]],
    "smtp_security": "starttls",
    "smtp_auth": "plain",
    "smtp_username": "reports@example.invalid",
    "smtp_credential": "SET_LOCALLY"
  }
]
```

Set `sender_verified=true` only after real provider/account verification.
Notices go to the signed-in user's verified address and require explicit review
or a separately bounded standing authorization. Unknown outcomes retain quota and
are never blindly resent; `make delivery-reconcile` recovers claims without
resending. Defaults allow 10 possible submissions per actor/day, 20 per workspace/day,
three explicit attempts and a one-hour approval window within a 24-hour lifetime,
further bounded by PDF expiry. See [ADR-008](docs/adr/0008-post-run-delivery.md)
and [uncertain-outcome recovery](docs/operations/local-operations.md#external-or-uncertain-outcomes).
Contract tests do not prove real sender authorization or inbox delivery.

**Recurring and mailbox services.** Review the exact published revision,
collection policy, recurrence and timezone before report-schedule activation;
each report occurrence needs a fresh file. JSON timers instead reuse their
explicitly saved values as described in [JSON starts](#start-from-a-webhook-or-json-timer). For IMAP, configure `CONNECTION_PROVIDERS` with a
reviewed TLS endpoint/account/folder policy in API and worker, then grant explicit
user consent. Existing-message intake and polling each need their own review.
The adapter never changes/deletes messages. See [ADR-010](docs/adr/0010-recurrence-and-fresh-inputs.md),
[web controls](apps/web/README.md) and [worker recovery](docs/operations/local-operations.md#work-does-not-advance).

### Files, versions and API contracts

CSV is UTF-8 (BOM allowed), comma-delimited, with nonempty unique first-row headers
and consistent row widths. Current upload ceilings are 25 MiB, 10,000 rows, 200 columns
and 10,000 characters per field. Previews are bounded and do not replace full
validation. XLSX uses one selected worksheet/header and bounded ZIP/XML inspection;
see [ADR-009](docs/adr/0009-bounded-xlsx.md). Parsing occurs outside API handlers.

Artifacts expire after seven days by default. Worker cleanup removes eligible
expired/unreferenced versions; accepted runs temporarily pin exact input snapshots
through their bounded deadline. Expired links do not regain authorization through
a run pin. `make artifacts-cleanup` is an explicit one-shot cleanup; preserve
paired database/bucket state and pause cleanup during recovery. See
[private artifact design](docs/adr/0003-private-artifacts.md).

Use the API's generated `/docs` for routes, payloads and current limits. Browser mutations
require the session, trusted Origin and CSRF token; independent webhook admissions
require their bearer token instead; drafts/publication use exact
ETags and idempotency keys. Published revisions pin installed implementation and
asset hashes. Exports are unresolved portable definitions and grant no authority.
The installed runtime is linear, with durable SQL state, bounded retries,
cancellation and separate private run access. Custom Python is admitted only
through the separately configured isolated profile, with one attempt per step.
See [publication](docs/adr/0004-workflow-publication.md), [runtime](docs/adr/0005-durable-runtime.md),
[filter contract](docs/adr/0011-bounded-table-filter.md),
[JSON/Python profile](docs/adr/0012-json-python-workflows.md) and the
[shared schema](packages/workflow-schema/README.md).

## Checks and contracts

```sh
make check
make build-web
make test-contracts
make test-integration
make test-oidc
make compose-check
```

`make check` runs Python lint, formatting, strict type checks, isolated tests,
JavaScript contract tests, frontend lint/types/unit tests and generated declaration
drift checks. `make build-web` additionally compiles and bundles the browser app.
Integration
tests use the real services from `make dev-up` and the same `.env` configuration
as the API. `make test-integration` fails if configuration is missing or a
dependency is unavailable. Integration tests create UUID-named disposable databases
using `.env.migrations` and remove only those databases afterward. They check
forced RLS, membership/owner constraints, context reset, migrations, account
revocation and HTTP session authorization. Workflow tests cover stale/concurrent
edits, idempotent publication, immutable history, role changes, artifact references
and export redaction. The real report journey tests publish the installed nodes,
run through private storage and verify exact totals, PDF output and failure
behavior; isolated runtime tests also use explicit synthetic handlers. Artifact
tests additionally create
private versioned `conceptflowai-test-*` buckets and remove only those buckets.
They use public local operator fixture credentials, overridable with
`CFA_OBJECT_STORE_TEST_ADMIN_ACCESS_KEY`/`CFA_OBJECT_STORE_TEST_ADMIN_SECRET_KEY`.
CI provisions PostgreSQL/Redis/S3 and uses isolated test buckets for cleanup tests.
`make test-oidc` is a separate opt-in test against the real local Keycloak profile;
start it with `make identity-up`. It signs in the synthetic account through the
provider's authorization form and the application's callback, then verifies its
workspace and logout. It never uses a password grant or fake provider success.

The authoritative JSON Schema, shared fixture and generated TypeScript type are
in [packages/workflow-schema](packages/workflow-schema/README.md). Python adds
linear graph and static binding checks to structural validation. These are
definition checks; installed execution availability is reported separately by
capabilities. To regenerate declarations after a schema change:

```sh
make generate-contracts
make check-contract-drift
```

Regenerate frontend HTTP types after backend changes with `pnpm --filter
@conceptflowai/web generate:api`; `make check-web` verifies their drift.

`make build` builds the nonroot API image with compiled frontend assets in a
separate Node build stage. Run artifact and runtime workers separately with their
own credentials. Infrastructure image tags are pinned; release digest pinning
and hosted deployment remain release work. Native wheel packaging is available
through `make package`. Dedicated browser-test,
AI evaluation and local backup/restore checks are documented separately. The
[synthetic restore proof](docs/operations/restore-proof.md) checks paired metadata
and native object recovery in disposable fixtures; it never authorizes promotion.
The [local operations runbook](docs/operations/local-operations.md) covers safe
triage, worker recovery, uncertain outcomes and the remaining hosted-release gates.
See the [local release profile](docs/operations/local-release.md) for supported
versions, feature flags, upgrade limits and packaged third-party notices, and the
[developer task guide](docs/developer-tasks.md) for targeted verification commands.

## Continuing development

Read [AGENTS.md](AGENTS.md), the [release profile](docs/operations/local-release.md)
and the relevant [architecture decisions](docs/adr/0001-foundation.md) before editing.
Keep task status, actual verification results and remaining work in local handoff
notes as described by the contributor instructions. Local planning/status documents
are deliberately excluded from Git, source archives and container build contexts;
a fresh checkout does not require them.
Review `.gitignore` and the staged diff, then create focused local commits after
verification unless the user asks otherwise. Report the commit hashes in the
handoff. Pushing to a remote requires explicit authorization; a local commit alone
does not update the GitHub page.
Architecture choices and gates are recorded in the
[foundation ADR](docs/adr/0001-foundation.md) and
[identity/tenancy ADR](docs/adr/0002-identity-tenancy.md), plus the
[artifact ADR](docs/adr/0003-private-artifacts.md) and
[workflow publication ADR](docs/adr/0004-workflow-publication.md) and
[durable runtime ADR](docs/adr/0005-durable-runtime.md).

### Local operator erasure and recovery

Owner requests fence new work; physical deletion requires the separate restricted
operator environment and an independently authenticated erasure journal. Review
[the workspace-erasure runbook](docs/operations/workspace-erasure.md) before using
the explicit plan, record, purge or restore-fence commands. `make operations-help`
prints the CLI without connecting to a service. No live erasure has been executed;
Operators must retain their own schema and acceptance records locally.

## License

ConceptFLowAI is available under the [MIT License](LICENSE). Packaged third-party
notices and font licenses are described in the [local release profile](docs/operations/local-release.md#license-inventory-and-reproducible-browser-notices).
