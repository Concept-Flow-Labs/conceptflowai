# ConceptFlowAI

ConceptFlowAI is a local visual workflow builder. Describe what each Action
should do, connect external services, and inspect the status and results of
each run. AI generates editable Python and checks how data passes between
steps. Start with a blank workflow or import a supported workflow definition.

## Install and start

Use **Python 3.13 or newer** on macOS or Linux. Install the local release from its Python
wheel. If you already have the `.whl` file, go straight to the commands below.
If you have GitHub repository access, download and unzip
**conceptflowai-python-distributions** under **Artifacts** in a successful
**Checks** run.
You can also build the wheel from the repository.
[Checks runs](https://github.com/shubhamdipt/conceptflowai/actions/workflows/checks.yml) · [Build instructions](docs/development.md#build-a-wheel-from-this-repository)

Open a terminal in the folder containing the wheel. Check that `python3 --version`
shows 3.13 or newer, then install it once.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install ./conceptflowai-0.1.0-py3-none-any.whl
```

An existing PostgreSQL server and a dedicated, empty database are prerequisites.
In the folder where you run ConceptFlowAI, put the database administrator's URL
in a private `.env` file. Replace the example connection details with your own.

```dotenv
DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@127.0.0.1:5432/conceptflowai
```

Run `conceptflowai init-db` once to create the restricted database roles and
apply migrations. Then start the app. [PostgreSQL setup](docs/operations/local-release.md#configure-postgresql)

```sh
conceptflowai init-db
conceptflowai start
```

Your browser opens automatically. Choose **Sign in to your workspace**. On a
new installation, the username is **`admin`** and the password is **`admin`**.

The app starts its API and workers. Leave the terminal open
while you work or want scheduled runs to start. Press **Ctrl+C** to stop. Your
workflow records live in PostgreSQL, and private files and settings live in
`~/.conceptflowai`. To return later, open a terminal in the same
folder, run `source .venv/bin/activate`, then `conceptflowai start`.

When a new release requires a database upgrade, stop the app, back up the
PostgreSQL database and installation home, and run `conceptflowai upgrade` from the updated environment.
Then run `conceptflowai start`. Pass the same `--home` to each command if you use
a custom location.

## Build and run your first workflow

1. In **Workflow library**, choose **Start blank workflow** to open the graph
   editor. Choose a node under **Available steps**. Select a node to configure
   it and drag between compatible ports to connect steps.
2. For an Action, [configure an AI provider](#configure-ai-assistance) and
   describe what the Action should do. Generate the Python function, then
   open **Schemas, approval & testing** and choose **Test this Action** to
   try it on its own.
   For a Connection Node, choose an operation and an approved account. For an
   AI Node, enter **Instructions**. Valid settings edits appear in the draft as
   you make them and are available immediately in **Test workflow**.
3. Open **Test workflow**, fill in any required inputs, and choose **Run
   preview**. Review the result and make any changes. Both tests are
   available before saving or approving Python source.
4. Choose **Save draft** to add the workflow to the library. Use **Run draft
   preview** to test a saved draft. Review and approve any Python source
   before choosing **Publish saved draft** to create a fixed version.
   Choose **Open workflow and runs** to run the published version with typed
   inputs. **Workflows** shows published workflows and **Draft Workflows**
   shows unpublished drafts and edits.

The first save assigns `No Name - <count>` if you leave the name blank. Use
**Fit View** to bring the whole workflow into view. On desktop, **Hide sidebar**
gives the canvas more room and **Full screen** expands the builder. Connection
operations use [approved account grants](docs/connectors.md). Writes require
approval during the run.

To build with natural language, open **Describe a workflow or step** under
**AI activity**. Choose **Entire workflow**, **Add after a step**, or
**Edit a step**, then describe what should happen and choose **Generate
proposal**. The planner may ask about missing inputs, decisions, or expected
results. It retries invalid proposals automatically. Review the proposal and choose **Use
proposal** for a new workflow or **Apply to draft** for a saved one. New
workflows stay in the builder until you save them. Keep the builder open to
retain unsaved edits. If the proposal adds an Action, choose **Generate
function** on that step to create its runnable code.
[Author a workflow or step with AI](docs/workflows.md#author-a-workflow-or-step-with-ai)

In the graph editor, select **Conditional Node** to choose between two paths in
a JSON workflow. Set a condition on a workflow input or earlier step output,
then connect **True** and **False** to their next steps. The run follows the
matching route and marks the other route as skipped.
Use **Multi-Conditions Node** for several exact values and a **Default** route.
Use **Merge Node** to rejoin the routes and pass the selected branch’s output
to the next step. A Merge selects its branch automatically when only one is
available. [Configure branching and merges](docs/workflows.md#conditional-nodes)

For independent work, choose **Enable parallel paths** under **Connect steps**.
Connect one step's output to multiple next steps, then connect their ends to a
**Join**. Choose whether the Join waits for every upstream step to succeed or
collects their outcomes after they finish. The run page shows each path's
status and what a pending Join is waiting for.
[Build parallel paths and joins](docs/workflows.md#parallel-paths-and-joins)

Choose **Edit** on a library card to open the saved draft in the graph editor.
Drafts created in the guided builder can still use **Open guided editor** for
their original linear editing and preview workflow.
[Working with workflows](docs/workflows.md)

Use **Workflow details** at the top of the editor to archive or delete a
workflow. To manage an archived workflow, choose **Archived** in the
library and then **Open** on its card. [Archive or delete a workflow](docs/workflows.md#archive-a-workflow)

## More you can do

| To do this | Open this guide |
| --- | --- |
| Generate or test a Python function and download its result as JSON, PDF or a named file | [Python functions](docs/workflows.md#create-a-python-function-workflow) · [AI assistance](docs/workflows.md#generate-a-function-with-ai) |
| Inspect the JSON a Python Action received and reuse it in an isolated test | [Debug an Action from a run](docs/workflows.md#debug-an-action-from-a-run) |
| Pass data through automatically or select and rename fields visually | [Map fields](docs/workflows.md#map-fields) |
| Preview through a selected step before the rest is ready | [Run through a step](docs/workflows.md#run-through-a-step) |
| Resume a failed linear or exclusive-branch run from its saved checkpoint | [Resume a failed workflow](docs/workflows.md#resume-a-failed-workflow) |
| Run on a schedule or from an authenticated webhook | [Webhooks and timers with typed inputs](docs/workflows.md#start-from-a-webhook-or-json-timer) |
| Connect to a database, API or outgoing webhook | [Connector catalog and permissions](docs/connectors.md) |
| Import mailbox attachments | [Mailbox inputs](docs/workflows.md#connect-a-mailbox) |
| Review workspace notices from the bell in the upper-right header | [Notifications](docs/workflows.md#usage-and-notifications) |
| Import, copy or archive a workflow | [Library and reuse](docs/workflows.md#reuse-a-workflow) |
| Permanently remove a workflow and its draft from the library | [Delete a workflow](docs/workflows.md#delete-a-workflow) |

Under **Available steps**, the graph editor offers **Action Node**,
**Connection Node**, **AI Node**, **Map Fields**, **Conditional Node**,
**Multi-Conditions Node**, **Merge Node**, and **Join**. Add a Conditional or
Multi-Conditions Node to enable Merge. Configure Python, a connector broker, or
a model as needed for your steps.

## Author a workflow in Python

Define a workflow with `conceptflowai.sdk.Workflow`. Use `after=` to declare
dependencies and `join()` to collect independent paths. Compile the typed graph
and validate it locally.

```sh
conceptflowai workflow compile workflow.py > workflow.json
conceptflowai workflow validate workflow.json
```

These commands work offline. See [Python workflow authoring](docs/workflows.md#author-a-workflow-in-python)
for the supported steps and Python source review.

## Configure AI assistance

Add your provider’s key to the same `.env` that contains `DATABASE_URL`.
Restrict the file to your user.

```sh
chmod 600 .env
```

Open `.env` in a text editor. For OpenAI, add the following line and replace
the placeholder with your own key.

```dotenv
OPENAI_API_KEY=your-key-here
```

Hosted presets include OpenAI, Anthropic (Claude), Google Gemini, Azure OpenAI,
Amazon Bedrock, Cohere, DeepSeek, Mistral, Groq, xAI, OpenRouter, Together AI,
and Fireworks AI. For Claude, use `ANTHROPIC_API_KEY`. For Gemini, use
`GEMINI_API_KEY`.
Restart the app from that folder and open **Settings**. The provider and model
selection applies across the workspace in your browser. To use an external
provider for Actions, allow it to process requirements and declared schemas
for the Action and connected values. Review any
Action context before submitting a generation or review request.
[All supported keys and Azure setup](docs/operations/local-release.md#ai-provider-keys)

AI is required for the Action chatbot and code generation. Published workflows
can run with the configured execution services. During guided Action generation,
the server checks Python syntax, the function signature and connected schemas.
It can align unambiguous field names while preserving their values and reports
the mapping in **Concept Flow AI Bot**. Test and accept the Action to record
approval of its exact generated source.

[Action Nodes, connectors and publishing](docs/workflows.md)

To offer your own list in the **Model** dropdown, set `PLANNING_ENABLED=true`
and add `PLANNING_PROVIDERS` to the same `.env`. Each provider entry declares its
endpoint and models. Use a custom policy for Ollama or another compatible
endpoint. Restart with `conceptflowai start` to apply the changes.
[Custom model example](docs/operations/local-release.md#custom-models) · [Standalone configuration template](.env.sample)

### Configure AI Nodes

AI Nodes use one operator-configured provider and model at execution time,
including during draft previews. Configure the provider's key or custom
policy as described above. Run `conceptflowai config` to find your private
`config.json`. In its `api` section, set `ai_node_provider` to the provider ID
and `ai_node_model` to an available model ID that supports JSON Schema output.
For Gemini, for example, use `gemini` and `gemini-3.8-flash`. Restart with
`conceptflowai start`.

The existing setup with only `ai_node_model` uses OpenAI Responses and requires
a dated OpenAI model ID and `OPENAI_API_KEY`. When a provider reports a
different model ID from the one requested, set `api.ai_node_reported_model` to
that exact ID. This can apply to Azure deployment names and provider aliases.

Each node sends its bound input and instructions to the configured endpoint
and returns text with up to 1,024 output tokens. Published workflows pin the
provider route and model. After changing these settings, revalidate and
publish a new revision.
[Provider IDs and keys](docs/operations/local-release.md#ai-provider-keys) ·
[AI Node limits and split-service configuration](docs/workflows.md#ai-nodes)

## Troubleshooting

Older file-report workflows remain in the library for lifecycle management and
run history. Their report steps have been retired. Create a new workflow with
the available steps to continue building. After upgrading, republish an existing
JSON workflow if its execution pins are out of date.

| If you see this | Try this |
| --- | --- |
| Startup asks for a PostgreSQL URL or reports an uninitialized database | Set `DATABASE_URL` in the launch directory's `.env` and run `conceptflowai init-db` for your dedicated database. For source development, use `make native-init`. [PostgreSQL setup](docs/operations/local-release.md#configure-postgresql) |
| The browser didn't open | Open the local URL printed by `conceptflowai start`. From another terminal with the environment active, `conceptflowai status` shows the running address. |
| Sign-in fails on an existing installation | Run `conceptflowai login` to see the username and password saved for that installation. |
| Sign-in on the split-service development server | Use `admin` / `admin`. For a local Keycloak realm seeded with the old login, see [Fixture sign-in](docs/development.md#fixture-sign-in). |
| A workflow won't publish or run | Review **Concept Flow AI Bot** in the guided builder or **Publication checks** in the graph editor. Correct the flagged settings and save the draft. Republish if the saved revision pins an older implementation. |
| A published workflow needs a new revision after an app or Python upgrade | Open its saved draft, validate it and publish a new revision. Update any schedules or webhooks that use the old revision. Your earlier results remain in the same app home. |
| A database connector reports `CONNECTOR_DRIVER_UNAVAILABLE` | Install the matching optional driver in the ConceptFlowAI environment and restart. [Database connector setup](docs/connectors.md#sql-databases--up-to-3-operations-each) |
| **Action Node** is disabled because Python is unavailable in Compose | Start with `./infra/compose/dev.sh up-python`. See [the contributor Python setup](docs/development.md#run-custom-python-in-the-contributor-stack). |
| Python functions are unavailable | Run `conceptflowai doctor` to check the isolation support on your computer. On Linux, Python steps require a working `bwrap` (bubblewrap). |
| **AI Node** is disabled | [Configure a runtime provider and model](#configure-ai-nodes) and restart. For contributor Compose, use the OpenAI launch command below or configure the services separately. |
| No AI provider appears in **Settings** | Start the app from the folder containing your `.env`. Check the key’s variable name and remove any explicit `PLANNING_ENABLED=false`. [Provider setup](docs/operations/local-release.md#ai-provider-keys) |
| **Generate code** reports `PYTHON_GENERATION_INVALID` | Retry **Generate code** on the same Action. If generation still fails, clarify what the Action should receive from the preceding step and what it should return. |
| AI generation says the planning worker could not verify the request | Retry from the saved draft after the planning worker finishes reloading. If the update includes a database migration, first rerun `./infra/compose/dev.sh up-python` to apply it. |

This release supports single-user local workflows, including conditional
routing in JSON workflows.
[Platform support and upgrading Python](docs/operations/local-release.md#native-wheel-installation)

## Contributing

For Docker-free development on macOS or Linux, install Git, Make, uv, Node.js 22,
and either Corepack or pnpm 10.11.0. Make uses Corepack when available to run the
project's pinned pnpm version. Set `DATABASE_URL` for your PostgreSQL database
in the checkout's `.env`. From the repository root, run `make bootstrap` and
`make native-init` once, then start these commands in two terminals:

| Terminal | Command | Runs |
| --- | --- | --- |
| Backend | `make native-backend` | API and workers with automatic source reload |
| Web | `make native-web` | Vite with frontend hot reload |

Open [the development app](http://localhost:8000/app/) and sign in with
`admin` / `admin` on a fresh checkout workspace. Each checkout stores this
mode's private files and settings in `.conceptflowai/`. Run
`CFA_DEV_RELOAD=false make native-backend` to disable backend reload.
[Docker-free contributor setup](docs/development.md#run-from-source-without-docker)

For the disposable Compose contributor fixture with isolated Python functions enabled,
install Git and Docker with Compose v2, then run:

```sh
./infra/compose/dev.sh up-python
```

Open [the development app](http://localhost:8000/app/) and sign in with `admin` /
`admin`. Repeating `up-python` reuses the same Docker Compose project and checks
the images with Docker's build cache. Use `--no-build` when the local images are
up to date. The contributor stack uses PostgreSQL and Redis. File services are
configured separately for mailbox imports or historical downloads.

API, browser, and worker source edits reload by default. To reduce background
CPU use while using the app, start with
`CFA_DEV_RELOAD=false ./infra/compose/dev.sh up-python`. Restart the affected
services after editing source in this mode. Use `./infra/compose/dev.sh up`
for development without the Python broker. Startup removes containers from the
contributor project that are no longer used by the selected configuration.
Run `./infra/compose/dev.sh check` to run contributor checks and
`./infra/compose/dev.sh down` to stop the stack while keeping its data.

For OpenAI-assisted workflow proposals and Action code in the development stack,
set `OPENAI_API_KEY` in the repo root's private `.env` and rerun
`./infra/compose/dev.sh up-python`. The launcher starts the planning worker and
the provider and model selectors list the OpenAI preset.

To enable AI Nodes on this stack, use the same private `OPENAI_API_KEY` and
start with a dated OpenAI Responses model ID available to your account.
Replace the placeholder with that ID.

```sh
CFA_DEV_AI_NODE_MODEL=your-dated-model-id ./infra/compose/dev.sh up-python --no-build
```

The runtime worker reads the key from a Compose secret. External model
processing must be allowed. Use the same model for later launches that need
to run workflows pinned to it.

For hot reload, troubleshooting, and building a wheel from source, see the
[development guide](docs/development.md#start-with-docker-compose).
From a bootstrapped checkout, run `make check` for the application checks and
`make test-docs` for guide links and code examples.
See [workflow integration tests and live AI evaluation](docs/development.md#workflow-integration-tests-and-live-ai-evaluation)
for the disposable runtime suite, step traces, and opt-in provider checks.

ConceptFlowAI is available under the [MIT License](LICENSE). Select
**Third-party licenses** in the web app footer to view license terms and
copyright notices for its dependencies.
