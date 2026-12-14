# Leapfrog

**A framework upgrade that finishes while you watch.**

Every Python team has one: the library upgrade that has been "next sprint" for a
year. Pydantic v1 to v2 is the classic. The official codemod does the mechanical
part, then stops, and what is left is a red test suite and a few hundred files of
hand work that nobody wants to own.

Leapfrog starts where the codemod stops. It runs the official `bump-pydantic`
codemod first, then sends every file that still needs work to a swarm of workers
on fast open-weight models, all at once. No change is kept unless the repo's own
tests say it is right, and no patch is written until every test passes. The run
ends with one number: how much of your test suite passes after Leapfrog, against
the codemod alone.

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

That run used the built-in fake model on the bundled fixture. Numbers on real
repos with real models are published here only once they are measured.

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

### Open-weight models only

The default model is GLM-5.3 (`accounts/fireworks/models/glm-5p3`, weights at
`zai-org/GLM-5.3`), for first attempts and retries. Every run checks `--model` and
`--escalate-model` against a list of models whose weights are public (each entry
names its Hugging Face repo, [`pricing.py`](src/leapfrog/pricing.py)) and stops
before any work if one is not on it. `--model auto` (Fireworks Nexus Auto) may route
to models that are not open-weight, so it needs `--allow-router` and prints a warning.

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
