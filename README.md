# Leapfrog

**A framework upgrade that finishes while you watch.**

Every Python team has one: the library upgrade that has been "next sprint" for a
year. Pydantic v1 to v2 is the classic. The official codemod does the mechanical
part, then stops, and what is left is a red test suite and a few hundred files of
hand work that nobody wants to own.

Leapfrog starts where the codemod stops. It runs the official `bump-pydantic`
codemod first, then sends every file that still needs work to a swarm of workers
on fast Fireworks models, all at once. No change is kept unless the repo's own
tests say it is right, and no patch is written until every test passes. The run
ends with one number, how much of your test suite passes after Leapfrog against
the codemod alone, and with `--open-pr` a draft pull request your team can review.

```text
$ leapfrog run tests/fixtures/tinyshop
[    0.5s] v1: 10/10 tests pass (100.0%)
[    2.4s] codemod: 0/10 tests pass (0.0%)
[    2.4s] round 1: 3 file(s) to the swarm
[    2.8s] ok   tinyshop/store.py: fewer v1 idioms, no test lost
[    2.8s] ok   tinyshop/models.py: fewer v1 idioms, no test lost
[    2.9s] fail tinyshop/money.py: no change
[    3.6s] ok   tinyshop/money.py (retry 1): +10 tests
[    4.0s] round 2: 10/10 tests pass (100.0%)

Leapfrog 100.0% vs codemod alone 0.0% of 10 tests passing across 1 repo
```

That run used the built-in fake model on the bundled fixture. Real results on five
public repos are under [The benchmark](#the-benchmark), reported repo by repo.

## How it works

1. **The suite.** Leapfrog builds two fresh virtualenvs with `uv`, one on Pydantic
   v1 and one on v2, from the repo's own metadata. The tests that pass on v1 today
   are "the suite"; everything is measured against them.
2. **The bar.** `bump-pydantic` runs, then the suite on v2. That pass rate is the
   codemod's score.
3. **The swarm.** Every file that still holds v1 idioms, or that a failing test's
   traceback points at, gets its own worker. Workers call the model in parallel
   (32 in flight by default) and each candidate is checked before it can count:
   - it must be valid Python, add no `skip`/`xfail`, and, in a test file, keep
     every test function and assertion: a candidate never wins by weakening tests;
   - the suite runs on a private copy of the repo with only that change; it is kept
     only if no passing test breaks and it gains tests or removes v1 idioms.
4. **Merge and retry.** Kept changes merge and the suite runs again; a merge that
   breaks a test backs out the culprit. Changes that only work together are tried
   together. Files still failing go round again with the test output (on
   `--escalate-model`).
5. **The gate.** A patch (`git apply`-able) is written only when the whole suite
   passes. Otherwise you get the scorecard and the list of failing tests.

## Run it

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run leapfrog run tests/fixtures/tinyshop          # the fixture, fake model, $0, no key
uv run leapfrog run https://github.com/<owner>/<repo> --ref <sha>
uv run leapfrog serve                                 # the live grid on 127.0.0.1:8765
uv run leapfrog bench                                 # the five benchmark repos, fake model
```

`--provider fake` is the default: deterministic, offline, no key, nothing spent.
It still counts tokens and prices them at `--price-model` (default: `--model`), so
a real run can be costed before it happens.

### Open a draft pull request

```sh
uv run leapfrog run . --provider fireworks --max-usd 2 --open-pr
uv run leapfrog run https://github.com/<you>/<repo> --provider fireworks --max-usd 2 --open-pr
```

When the suite goes fully green, Leapfrog commits the patch on a new branch
(`leapfrog/pydantic-v2-<time>`) on top of the exact commit it ran on, opens a
**draft** pull request, and comments a scorecard: tests passing before (v1), after
the codemod alone and after Leapfrog, files changed, model calls, tokens, cost and
time. A red run opens nothing; you get the scorecard and the failing tests locally.

It uses the GitHub API through `gh` with your existing `gh auth login` (no git
credentials needed), and checks the repo and your access before the first paid
model call. `--repo owner/name` and `--base <branch>` override the defaults. A
local checkout must have its Python files committed, since the PR is built on `HEAD`.

### GitHub Action

```yaml
# .github/workflows/leapfrog-upgrade.yml (full file: examples/leapfrog-upgrade.yml)
on: workflow_dispatch
permissions: { contents: write, pull-requests: write }
jobs:
  upgrade:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: lcbasu/leapfrog@main
        with:
          fireworks-api-key: ${{ secrets.FIREWORKS_API_KEY }}
          max-usd: "2"
```

The action ([`action.yml`](action.yml)) runs the same `--open-pr` flow with the
workflow's `GITHUB_TOKEN`. Turn on *Settings > Actions > General > Allow GitHub
Actions to create and approve pull requests*. `provider: fake` dry-runs the whole
flow for $0. It defaults to `model: auto` (Fireworks Nexus Auto).

### Models

The default model is GLM-5.3 (`accounts/fireworks/models/glm-5p3`, weights at
`zai-org/GLM-5.3`), for first attempts and retries. Every run checks `--model` and
`--escalate-model` against a list of models whose weights are public (each entry
names its Hugging Face repo, [`pricing.py`](src/leapfrog/pricing.py)) and stops
before any work if one is not on it. `--model auto` (Fireworks Nexus Auto) may route
to models that are not open-weight, so it needs `--allow-router` and prints a warning.
With it, each line of the log names the model Auto picked, and spend is taken from
Fireworks' own per-call cost (`usage.cost`), so routed calls are priced exactly.

### With Fireworks

```sh
export FIREWORKS_API_KEY=...
uv run leapfrog bench --provider fireworks --max-usd 10
```

| Flag | Default | Meaning |
|---|---|---|
| `--model` | `accounts/fireworks/models/glm-5p3` | First attempt. Open-weight models only. |
| `--escalate-model` | same as `--model` | Retries after a failed test run, with the test output. |
| `--allow-router` | off | Allow `--model auto`; the run is then not open-weight-only. |
| `--max-usd` | none | Hard cap. Each call reserves its worst case first, so spend cannot pass the cap even with every worker in flight. |
| `--workers` / `--test-workers` | 32 / CPU count | Model calls and test runs at once. |
| `--timeout` / `--retries` | 120 s / 4 | Per model call; 408, 409, 425, 429 and 5xx retry with backoff. |

### Trace a run in Sentry

```sh
uv sync --extra sentry
export SENTRY_DSN=...            # your project's DSN; tracing is off without it
uv run leapfrog run tests/fixtures/tinyshop --provider fireworks --max-usd 0.10 --trace-content
```

With `SENTRY_DSN` set, every run is one trace in Sentry's
[Agent Tracing](https://docs.sentry.io/product/agents/) shape: the run is the
`Leapfrog swarm` agent; each file is a `Leapfrog file worker` agent (`Leapfrog retry
worker` on a retry) with a `chat` span per model call (requested and answering model,
input, cached, output and reasoning tokens, the billed cost Fireworks reported, HTTP
attempts) and `execute_tool` spans for each check: `check_candidate`, `verify_candidate`,
`verify_merge`, `verify_together`, plus `build_env`, `run_suite_v1`, `bump_pydantic` and
`run_suite_codemod` for the baselines. A rejected answer is a failed `check_candidate`
with an `error.type` (`syntax_error`, `no_change`, `weakens_tests`, ...), so it lands in
the Tool Errors widget. A file's attempts share one `gen_ai.conversation.id`, so
Conversations replays each file's upgrade turn by turn.

Prompts and answers are repo source code, so they are recorded only with
`--trace-content` (or `LEAPFROG_TRACE_CONTENT=1`); counts, costs, timings and outcomes
always are. Trace headers are never sent to Fireworks or GitHub. Without `SENTRY_DSN`,
or without the `sentry` extra, nothing changes.

### Reproduce the benchmark

```sh
export FIREWORKS_API_KEY=...
scripts/real-run.sh      # bench --provider fireworks --max-usd 10 -> results/<UTC time>/
```

It saves `bench.json`, the log and each repo's events under `results/`, and rewrites
the results table in [`docs/submission.html`](docs/submission.html).

A repo that needs special setup takes a TOML spec (`--spec`), the same shape as
[`bench/repos.toml`](bench/repos.toml): install arguments per side, pytest
arguments, deselected tests, `PYTHONPATH`.

## The benchmark

[`bench/repos.toml`](bench/repos.toml) pins five public repos at their last
Pydantic v1 commit. Each suite is green on v1; none is green on v2 after
`bump-pydantic`.

| Repo | Why it is in |
|---|---|
| pydantic-sqlalchemy | Smallest: the codemod changes nothing |
| fastapi-utils | Almost done after the codemod; the rest is v1 internals |
| geojson-pydantic | Validators and custom types |
| pydantic-cli | The hard one: `ModelField` internals in 17 files |
| openapi-schema-pydantic | Scale: 54 model files |

### Results (16 Dec 2026, GLM-5.3 on Fireworks, [`results/20261216T101409Z`](results/20261216T101409Z/bench.json))

| Repo | Tests | Codemod alone | Leapfrog | Patch | Swarm s | USD |
|---|---:|---:|---:|---|---:|---:|
| pydantic-sqlalchemy | 4 | 0 | **4 (100%)** | written | 22.1 | 0.022 |
| fastapi-utils | 62 | 55 | **62 (100%)** | written | 24.3 | 0.027 |
| geojson-pydantic | 127 | 0 | **127 (100%)** | written | 66.0 | 0.081 |
| pydantic-cli | 33 | 0 | 27 (81.8%) | withheld, 6 failing | 140.5 | 0.248 |
| openapi-schema-pydantic | 20 | 0 | 15 (75.0%) | withheld, 5 failing | 134.8 | 0.199 |
| **All 5** | **246** | **55 (22.4%)** | **235 (95.5%)** | 3 of 5 | 387.6 | 0.577 |

Read it straight:

- **3 of 5 repos went fully green** and got a patch; 2 did not, so Leapfrog proposed nothing for them (11 tests still fail).
- **geojson-pydantic is 127 of the 246 tests** (52%). Without it: 108 of 119 (90.8%) vs 55 of 119 (46.2%) for the codemod.
- **All 55 codemod passes are fastapi-utils.** On the other four repos the codemod alone passes 0 tests.
- Per-repo average, each repo weighted equally: 91.4% vs 17.7%.
- **Time:** 6.5 min is the five swarms added up (repos run one after another); 7.8 min end to end with setup, v1 baseline and codemod.
- **Cost:** $0.58 is 82 calls' tokens (149,941 in, 83,382 out) at GLM-5.3 list prices.
- This run used GLM-5.3 directly, not Nexus Auto. A Nexus Auto check on the fixture (19 Dec): 10 of 10, 3 calls, $0.005 billed, draft PR opened.

## Safety

- Target repos run in their own virtualenvs, never the host's packages. Their
  tests see a scrubbed environment (no API keys, tokens or cloud credentials), a
  private `HOME`, and a hard timeout. That isolates packages and secrets; it is not
  a jail for hostile code, so only point Leapfrog at repos whose tests you would run.
- The web view binds to 127.0.0.1 and only starts runs for requests from its own
  page (loopback `Host`, matching `Origin`).
- Tests never call a model: CI has no key and needs none.

## Development

```sh
uv run ruff format --check src tests && uv run ruff check src tests
uv run mypy
uv run pytest            # unit + integration (integration builds venvs with uv)
```

## License

Dual licensed under [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE), at your option.
