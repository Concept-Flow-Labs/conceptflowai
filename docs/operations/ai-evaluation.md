# Synthetic AI planning evaluation

`conceptflowai.planning.live_evaluation` evaluates the pinned 100-case synthetic
planning corpus. It reads that corpus, its legacy synthetic edit fixture and its current example;
there is no workspace, artifact, database, connector or email access. CSV sample
rows and expected answers stay outside model requests. Model context contains
only the case request, column names, optional synthetic draft and installed
contracts. Evaluation uses the ordinary planner prompt, provider adapter and
compiler, then checks the response against the independent case expectations.

The default is a one-case dry run. It writes a new private checkpoint and makes
no provider calls:

```sh
uv run --locked python -m conceptflowai.planning.live_evaluation \
  --provider openai --model gpt-6-luna
```

Provider/model IDs must exist in operator configuration loaded from `.env` and the
environment; credential values are never written to evidence or console output. The CLI uses a local
configuration copy to allow provider selection; it does not enable deployment
planning, change `.env`, alter privacy settings or accept an endpoint/key flag.
Configured origin allowlists and provider wire limits apply. Explicit execution
sends synthetic planning context to that configured provider and can incur cost:

```sh
uv run --locked python -m conceptflowai.planning.live_evaluation \
  --provider openai --model gpt-6-luna --execute
```

Default execution allows at most 40,000 charged tokens and 20,000 microUSD
($0.02). Every request first reserves those entire amounts, so the default
budget may stop a repair after the first response. Raising a run's caps requires
explicit flags. A reviewed corpus run can request up to 100 cases:

```sh
uv run --locked python -m conceptflowai.planning.live_evaluation \
  --provider openai --model gpt-6-luna --execute \
  --max-cases 100 --max-tokens 500000 --max-cost-microusd 1000000
```

Run limits cannot exceed 500,000 tokens or 1,000,000 microUSD ($1), and the shared
UTC-day ledger also enforces the lower configured daily limits. Its daily limits
cannot increase mid-period through a policy version change. The evaluation
ledger accounts only for this command; application planning and earlier probes
have separate accounting. These are conservative admission/accounting controls,
not a guarantee about an external provider's final invoice.

Execution requires configured input/output prices. The maximum configured token
rate, multiplied by the 40,000-token attempt bound, must fit the fixed 20,000
microUSD reservation. Unpriced or more expensive models stop before dispatch;
the tool does not invent a zero-dollar price. The current low-cost configured
OpenAI policy fits this bound. Configure other provider policies explicitly.

`cache_write_microusd_per_million` is an optional total write-rate ceiling.
As of 19 November 2026, GPT-6 Luna lists $0.10 input, $0.01 cached input,
$0.125 default cache writes and $0.50 output per million tokens.
[OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-6-luna).
Automatic implicit caching may write tokens even without explicit cache options.
The caching guide specifies total write rates of 1.25x for default 30-minute
storage and 2.5x for 12-hour storage. The configured 250,000 microUSD ceiling
($0.25 per million) uses that higher multiplier; it is an upper accounting bound,
not an invoice quote. The CLI does not request longer cache storage.
[OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching).

Normalized input contains ordinary, cached-read and cache-write tokens. Pricing
subtracts reads and writes before charging ordinary input, and bills writes once
at the configured ceiling. Missing optional split detail remains unknown in the
receipt; where a ceiling exists, unattributed input is conservatively bounded.
Positive writes without a configured ceiling retain unknown pricing. Invalid
cache-read/write sums are rejected. An unset new ceiling preserves the legacy
reviewed policy hash; configuring the default Luna ceiling intentionally changes
that policy pin. Historical checkpoints and unknown charges are never repriced.

At most two compiler/schema repairs may follow the original response, bounded
also by the configured planner attempt limit and remaining budget. Repair input
contains the bounded previous candidate and compiler issue codes/paths. Semantic
oracle failures never trigger repairs and expected answers/sample rows are
never given to the model. Network, authentication, rate-limit and unknown-outcome
failures stop the run without retries, even if an adapter marks them retryable.

The shared ledger is `.cache/planning-evaluation/budget.v1.json`. All evaluator
invocations use it, including runs with different checkpoint names or models.
It uses a private directory, mode-0600 regular file, no symlinks or hardlinks,
nonblocking exclusive lock, checksummed bounded JSON and fsync before dispatch.
Partial/corrupt existing files fail closed. A crashed reservation is retained;
there is no automatic release or provider-usage reconciliation. Do not delete or
replace the ledger to bypass a daily budget. Keep unresolved reservations and
inspect private evidence before any separately authorized follow-up request.
Known final receipts settle token usage and cost at the configured pricing
ceiling. Unknown/nonfinal usage retains both
full reservations and any larger observed lower bound. Overage is recorded and
blocks further admission for that UTC day.

Checkpoints default to new files under the same private directory. `--output`
may select a new path in a private mode-0700 directory; existing paths are never
overwritten. Each bounded checkpoint stores case IDs, version/hash pins, private
responses, usage settlements, first and final attempt verdicts, stop reasons and
missing case IDs. Returned bounded responses are still compiled and evaluated
when cost is unknown; the run then stops before further calls. It excludes API
keys, raw request prompts and CSV sample rows.
Provider output may echo synthetic instructions, so treat checkpoints as private
and remove unneeded copies after review. Preserve the usage ledger independently.
Use `--start-at N --max-cases M` to select a later contiguous corpus segment in a
new checkpoint after reviewing previous evidence; default reruns select case0.

Stdout contains only safe aggregate counts, model/provider IDs, accounting and
classified stop reasons. Exit0 is a successful dry run, exit1 means a known
response failed deterministic checks, exit2 denotes incomplete live evaluation
or human review, and exit3 is a safe configuration/file failure. Provider usage
uncertainty or budget exhaustion is recorded as an incomplete run. The report
always retains `manual_review_status=pending` and `release_gate=incomplete`.
First-attempt passes are separate from final passes after schema repair. A valid
contract is not evidence that business clarification or explanation is adequate.
Injected/mock providers are explicitly labeled test evidence and never marked
as verified live-provider evidence.

For recorded synthetic outputs without model calls, use the existing evaluator:

```sh
uv run --locked python -m conceptflowai.planning.evaluation \
  --responses recorded-responses.json --output replay-evaluation.json
```

Fixture integrity and oracle self-tests establish coverage and arithmetic only;
they do not establish live model accuracy or completed human review. Updating
corpus/draft pins in the CLI requires reviewing the changed synthetic inputs.

## Aggregate1.1.0 evaluation inputs

The current default is `planning_cases.v2.json` with prompt `report-planner-v4`.
The evaluator pins the corpus, legacy1.0.0 edit fixture and new1.1.0 example
independently before a checkpoint or provider call. The v1 corpus and recorded
verdicts are retained. Four nonempty-count oracles now name `count_nonempty`, and
three samples test blanks, whitespace and zero. The100 IDs and release flags
remain the same. Independent synthetic proposals and arithmetic/PDF tests prove
implementation support, not live-model quality. Changing these inputs never
resets the ledger, releases an unknown reservation or permits another call above
the daily ceiling. No additional live evaluation was performed for this change.
