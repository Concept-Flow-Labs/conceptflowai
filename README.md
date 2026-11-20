# ConceptFlowAI

Build workflows on a visual canvas and run them on your computer. Turn a CSV or
Excel workbook into a PDF report, or build a workflow that takes form inputs and
returns a result through Python functions and connected services.

## Install and start

Use **Python 3.13 or newer** on macOS or Linux. Install the local release from its Python
wheel. If you already have the `.whl` file, go straight to the commands below.
When available, you can get it from a successful GitHub **Checks** run by
downloading and unzipping **conceptflowai-python-distributions** under **Artifacts**.
You can also build the wheel from the repository.
[Checks runs](https://github.com/shubhamdipt/conceptflowai/actions/workflows/checks.yml) · [Build instructions](docs/developer-tasks.md#build-a-wheel-from-this-repository)

Open a terminal in the folder containing the wheel. Check that `python3 --version`
shows 3.13 or newer, then install it once.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install ./conceptflowai-0.1.0-py3-none-any.whl
```

Start the app with one command.

```sh
conceptflowai
```

Your browser opens automatically. Choose **Sign in to your workspace**. On a
new installation, the username is **`admin`** and the password is **`admin`**.

The app starts everything it needs to run workflows. Leave the terminal open
while you work or want scheduled runs to start. Press **Ctrl+C** to stop. Your
work is saved in `~/.conceptflowai`. To return later, open a terminal in the same
folder, run `source .venv/bin/activate`, then `conceptflowai`.

## Build and run your first workflow

1. In **Workflow library**, choose **Start blank workflow**, enter a name and
   select **Create workflow**.
2. For a report, add **Read CSV** or **Read XLSX**, **Calculate metrics**,
   **Create PDF**, and **Report result**. Connect their handles in that order.
   You can also pick **From step** and **To step**, then choose **Connect**.
3. Select each step to review its settings. Use your file's exact column names
   and choose the calculation you want. Choose **Apply step settings**, then
   **Save draft**. Fix any issues listed under **Draft validation**.
4. Choose **Publish saved draft**, then **Open workflow and runs**. Upload your
   file and wait for **File validated**. Choose **Run report**, then **Download
   PDF** on the successful run.

Publishing fixes the version used by a run. You can keep editing the draft and
publish a new version when you're ready. For a workflow that takes typed form
values instead of an uploaded file, start with a **Python function**. [Canvas and Python workflow guide](docs/workflows.md)

## More you can do

| To do this | Open this guide |
| --- | --- |
| Filter rows, calculate totals or work with Excel worksheets | [Data and calculations](docs/workflows.md#calculations-and-data-rules) · [Filters](docs/workflows.md#filter-report-rows) |
| Define inputs and outputs, test Python or generate a function from a description | [Python functions](docs/workflows.md#create-a-python-function-workflow) · [AI assistance](docs/workflows.md#use-ai-assistance) |
| Run on a schedule or from an authenticated webhook | [Recurring reports](docs/workflows.md#set-up-recurring-reports) · [Webhooks and timers](docs/workflows.md#start-from-a-webhook-or-json-timer) |
| Read from an external service or review an action before it writes | [Connector catalog and permissions](docs/connectors.md) |
| Import mailbox attachments or send a reviewed report link | [Mailbox inputs](docs/workflows.md#connect-a-mailbox) · [Email notices and verified-account requirements](docs/workflows.md#send-a-report-by-email) |
| Start from a template, copy a workflow, or archive it | [Library and reuse](docs/workflows.md#reuse-a-workflow) |

Reports, manual runs and schedules work with the initial setup. Add account
credentials only when you choose an integration that needs them.
[Configure an integration](docs/operations/local-release.md#configure-an-integration)

## Troubleshooting

| If you see this | Try this |
| --- | --- |
| The browser didn't open | Open the local URL printed by `conceptflowai`. From another terminal with the environment active, `conceptflowai status` shows the running address. |
| Sign-in fails on an existing installation | Run `conceptflowai login` to see the username and password saved for that installation. |
| A workflow won't publish or run | Read **Draft validation**, apply the corrected settings, save the draft and publish it. For a report, select a validated file matching the published reader. |
| A published workflow stops running after a Python upgrade | Open its saved draft, validate it and publish a new revision. Update any schedules or webhooks that use the old revision. Your earlier results remain in the same app home. |
| A scheduled report doesn't start | Keep the app running, activate the schedule, and enroll a fresh matching file for each occurrence. |
| Python functions are unavailable | Run `conceptflowai doctor` to check the isolation support on your computer. On Linux, Python steps require a working `bwrap` (bubblewrap). |

This release supports single-user local workflows with steps connected in a
line. We tested reports and isolated Python steps on macOS with CPython 3.13,
3.14 and 3.15, and reports on Linux ARM64 with CPython 3.15.
[Platform support and upgrading Python](docs/operations/local-release.md#native-wheel-installation)

For development, packaging and operating services separately, see the
[contributor guide](docs/developer-tasks.md). Contributions follow
[AGENTS.md](AGENTS.md). ConceptFlowAI is available under the [MIT License](LICENSE).
