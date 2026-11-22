# ConceptFlowAI

ConceptFlowAI is a local visual workflow builder. Describe what each Action
should do, connect external services, and inspect the status and results of
each run. AI generates editable Python and checks how data passes between
steps. Report templates support file-based workflows.

## Install and start

Use **Python 3.13 or newer** on macOS or Linux. Install the local release from its Python
wheel. If you already have the `.whl` file, go straight to the commands below.
When available, you can get it from a successful GitHub **Checks** run by
downloading and unzipping **conceptflowai-python-distributions** under **Artifacts**.
You can also build the wheel from the repository.
[Checks runs](https://github.com/shubhamdipt/conceptflowai/actions/workflows/checks.yml) · [Build instructions](docs/development.md#build-a-wheel-from-this-repository)

Open a terminal in the folder containing the wheel. Check that `python3 --version`
shows 3.13 or newer, then install it once.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install ./conceptflowai-0.1.0-py3-none-any.whl
```

Start the app with one command.

```sh
conceptflowai start
```

Your browser opens automatically. Choose **Sign in to your workspace**. On a
new installation, the username is **`admin`** and the password is **`admin`**.

The app starts everything it needs to run workflows. Leave the terminal open
while you work or want scheduled runs to start. Press **Ctrl+C** to stop. Your
work is saved in `~/.conceptflowai`. To return later, open a terminal in the same
folder, run `source .venv/bin/activate`, then `conceptflowai start`.

## Build and run your first workflow

1. [Enable an AI provider](#configure-ai-assistance). Open **Settings**, choose
   a provider and model, and allow external Action processing if needed.
2. In **Workflow library**, choose **Start blank workflow**. Enter a **Workflow
   name** and select **Create workflow** to open the canvas.
3. Under **Available steps**, add an **Action Node**. Enter its **Requirements**
   and choose **Generate function**. The app saves the draft, checks connected
   steps, infers the input and output schemas, and displays the editable
   **Python code** in the Action. The saved Action gets an AI-generated name
   on the canvas and in both **Connect steps** dropdowns. Use **Review & save
   with AI** after editing to update the code and name.
4. Add further Actions or choose a connector in a **Connection Node**. The
   canvas appends each node to the workflow. **AI activity** tracks generation,
   schema checks and application to the draft.
5. Open **Schemas, approval & testing** to test and approve the saved source.
   Save the draft, resolve **Draft validation** issues and choose **Publish
   saved draft**. Open the workflow to supply inputs and run it.

Choose **Full screen** in the builder to give the canvas more room. The full
screen toolbar keeps workflow actions visible and opens the step palette,
settings, connections, AI activity and draft validation. Press **Esc** to return
to the standard layout. Use **Fit View** in the canvas controls to bring the
workflow’s steps into view after panning or zooming.

To edit an existing workflow, open **Workflows** and choose **Edit draft** on
its card. Change a step or use **Workflow details** to edit the name and
description, then choose **Save draft**. Publish when you want runs to use a
new version. [Editing a saved workflow](docs/workflows.md#edit-an-existing-workflow)

Use **Workflow details** at the top of the editor to archive or delete a
workflow. To manage an archived workflow, choose **Archived** in the library
and then **Open archived draft** on its card. [Archive or delete a workflow](docs/workflows.md#archive-a-workflow)

## More you can do

| To do this | Open this guide |
| --- | --- |
| Filter rows, calculate totals or work with Excel worksheets | [Data and calculations](docs/workflows.md#calculations-and-data-rules) · [Filters](docs/workflows.md#filter-report-rows) |
| Generate or test a Python function and download its result as JSON, PDF or a named file | [Python functions](docs/workflows.md#create-a-python-function-workflow) · [AI assistance](docs/workflows.md#generate-a-function-with-ai) |
| Run on a schedule or from an authenticated webhook | [Schedules with file inputs](docs/workflows.md#set-up-recurring-reports) · [Webhooks and timers with typed inputs](docs/workflows.md#start-from-a-webhook-or-json-timer) |
| Read from an external service or review an action before it writes | [Connector catalog and permissions](docs/connectors.md) |
| Import mailbox attachments | [Mailbox inputs](docs/workflows.md#connect-a-mailbox) |
| Copy or archive a workflow, or use an available template | [Library and reuse](docs/workflows.md#reuse-a-workflow) |
| Permanently remove a workflow and its draft from the library | [Delete a workflow](docs/workflows.md#delete-a-workflow) |

## Configure AI assistance

Add your provider’s key to a private file named `.env` in the folder where you
run `conceptflowai start`. This command creates the file if needed and gives
only your user access.

```sh
touch .env && chmod 600 .env
```

Open `.env` in a text editor. For OpenAI, add the following line and replace
the placeholder with your own key.

```dotenv
OPENAI_API_KEY=your-key-here
```

For Claude, use `ANTHROPIC_API_KEY`. For Google Gemini, use `GEMINI_API_KEY`.
Restart the app from that folder and open **Settings**. The provider and model
selection applies across the workspace in your browser. To use an external
provider for Actions, allow it to process requirements and declared schemas
for the Action and connected values. Review any
report-planning context separately when you submit a report request.
[All supported keys and Azure setup](docs/operations/local-release.md#ai-provider-keys)

AI is required to build with Action and Connection Nodes. The library and
canvas link to **Settings** when no provider is enabled. Published workflows
and saved reports remain available to run without AI.

Action generation infers input and output schemas, checks compatibility with
connected steps, and sets up the run form when the first Action starts with
blank inputs. A connector mismatch can add an editable Action to transform the
data. Any missing values become runtime inputs. **Review & save with AI**
sends edited Python and its declared schemas to the configured model. The app
checks the reviewed code for Python syntax and a compatible function signature.
You can inspect suggested changes before saving. Test the saved code with
representative inputs and approve it before publication.

Use the **×** on a canvas item to remove it. **Revert unsaved changes** restores
the saved draft. [Action Nodes, connectors and publishing](docs/workflows.md)

To offer your own list in the **Model** dropdown, set `PLANNING_ENABLED=true`
and add `PLANNING_PROVIDERS` to the same `.env`. Each provider entry declares its
endpoint and models. Restart with `conceptflowai start` to apply the changes.
[Custom model example](docs/operations/local-release.md#custom-models) · [Standalone configuration template](.env.sample)

## Troubleshooting

| If you see this | Try this |
| --- | --- |
| The browser didn't open | Open the local URL printed by `conceptflowai start`. From another terminal with the environment active, `conceptflowai status` shows the running address. |
| Sign-in fails on an existing installation | Run `conceptflowai login` to see the username and password saved for that installation. |
| Sign-in on the split-service development server | Use `admin` / `admin`. For a local Keycloak realm seeded with the old login, see [Fixture sign-in](docs/development.md#fixture-sign-in). |
| A workflow won't publish or run | Read **Draft validation**, apply the corrected settings, save the draft and publish it. For a report, select a validated file matching the published reader. |
| A published workflow needs a new revision after an app or Python upgrade | Open its saved draft, validate it and publish a new revision. Update any schedules or webhooks that use the old revision. Your earlier results remain in the same app home. |
| A scheduled report doesn't start | Keep the app running, activate the schedule, and enroll a fresh matching file for each occurrence. |
| **Action Node** is disabled because Python is unavailable in Compose | Start with `./infra/compose/dev.sh up-python`. See [the contributor Python setup](docs/development.md#run-custom-python-in-the-contributor-stack). |
| Python functions are unavailable | Run `conceptflowai doctor` to check the isolation support on your computer. On Linux, Python steps require a working `bwrap` (bubblewrap). |
| No AI provider appears in **Settings** | Start the app from the folder containing your `.env`. Check the key’s variable name and remove any explicit `PLANNING_ENABLED=false`. [Provider setup](docs/operations/local-release.md#ai-provider-keys) |
| AI generation says the planning worker could not verify the request | Start a new request from the current draft. If it fails again, restart the app. In the contributor stack, run `./infra/compose/dev.sh restart planning` before retrying. |

This release supports single-user local workflows with steps connected in a
line. We tested reports and isolated Python steps on macOS with CPython 3.13,
3.14 and 3.15, and reports on Linux ARM64 with CPython 3.15.
[Platform support and upgrading Python](docs/operations/local-release.md#native-wheel-installation)

## Contributing

Install Git and Docker with Compose v2. From the repository root, start the local
development stack with isolated Python functions enabled:

```sh
./infra/compose/dev.sh up-python
```

Open [the development app](http://localhost:8000/app/) and sign in with `admin` /
`admin`. Repeating `up-python` reuses the same Docker Compose project and checks
the images with Docker's build cache. Run `./infra/compose/dev.sh up-python --no-build`
to skip image builds when the local images are up to date. Use
`./infra/compose/dev.sh up` for development without the Python broker.
Run `./infra/compose/dev.sh check` to run contributor checks and
`./infra/compose/dev.sh down` to stop the stack while keeping its data.

For OpenAI-assisted workflow and Python generation in the development stack,
set `OPENAI_API_KEY` in the repo root's private `.env` and rerun
`./infra/compose/dev.sh up-python`. The launcher starts the planning worker and
the provider and model selectors list the OpenAI preset.

For hot reload, troubleshooting, and building a wheel from source, see the
[development guide](docs/development.md#start-with-docker-compose).

ConceptFlowAI is available under the [MIT License](LICENSE).
