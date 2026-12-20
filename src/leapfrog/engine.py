"""The upgrade: v1 baseline, codemod baseline, then a verified parallel swarm.

1. Baseline: the repo's suite on Pydantic v1 defines "the suite" (the tests that pass today).
2. Codemod: bump-pydantic, then the suite on Pydantic v2. That pass count is the bar to beat.
3. Swarm, in rounds. Every file that still has v1 idioms or that a failing test points at
   gets a worker. All workers run at once; each candidate is verified by the suite in its
   own copy of the repo and kept only if no passing test breaks and it moves the repo
   forward. Kept candidates merge and the merged repo is verified again. Files still
   failing go round again with the test output, on the escalation model.
4. The patch is written only when every test in the suite passes.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path

from leapfrog import guard, migration, telemetry, workspace
from leapfrog.codemod import run_bump_pydantic
from leapfrog.errors import BudgetExceededError, ConfigError, ProviderError, SandboxError
from leapfrog.events import Emitter, Phase, Tile
from leapfrog.meter import Meter
from leapfrog.prompt import MAX_OUTPUT_TOKENS, build_messages, extract_code, output_allowance
from leapfrog.providers.base import Completion, CompletionRequest, FileTask
from leapfrog.sandbox import Env, build_env, run_tests
from leapfrog.spec import RepoSpec
from leapfrog.testreport import MAX_FILES_PER_NAME, TestReport, implicated_files, quoted_names

DEFAULT_WORKERS = 32
DEFAULT_MAX_ROUNDS = 5  # import errors surface one layer at a time, so fixes need a few rounds
DEFAULT_MAX_ATTEMPTS = 3
MAX_FILE_CHARS = 60_000  # larger files would not fit one answer; they are reported, not truncated
MAX_FAILURE_CONTEXT_CHARS = 6_000
REMAINING_FAILURES_SHOWN = 10
SAME_ERROR_IDS_SHOWN = 8


@dataclass(frozen=True, slots=True)
class Options:
    model: str
    escalate_model: str
    workdir: Path  # scratch for this run: envs, copies, trial repos
    out_dir: Path  # what the user keeps: events, scorecard, patch
    clones_dir: Path  # GitHub clones, shared across runs
    workers: int = DEFAULT_WORKERS
    test_workers: int = field(default_factory=lambda: os.cpu_count() or 4)
    max_rounds: int = DEFAULT_MAX_ROUNDS
    max_attempts: int = DEFAULT_MAX_ATTEMPTS

    def validate(self) -> None:
        for flag, value in (
            ("--workers", self.workers),
            ("--test-workers", self.test_workers),
            ("--rounds", self.max_rounds),
            ("--attempts", self.max_attempts),
        ):
            if value < 1:
                raise ConfigError(f"{flag} must be at least 1.")


@dataclass(frozen=True, slots=True)
class Scorecard:
    repo: str
    suite: int
    codemod_passed: int
    leapfrog_passed: int
    files_codemod_changed: int
    files_sent: int
    files_accepted: int
    files_escalated: int
    rounds: int
    calls: int
    input_tokens: int
    output_tokens: int
    usd: float
    model: str
    escalate_model: str
    codemod_seconds: float
    swarm_seconds: float
    total_seconds: float
    green: bool
    patch: str | None
    stopped_by_budget: bool
    remaining_failures: tuple[str, ...]

    @property
    def codemod_rate(self) -> float:
        return self.codemod_passed / self.suite if self.suite else 0.0

    @property
    def leapfrog_rate(self) -> float:
        return self.leapfrog_passed / self.suite if self.suite else 0.0


@dataclass(frozen=True, slots=True)
class _Baseline:
    original: Path
    files: list[str]
    suite: frozenset[str]
    codemod_passed: int
    codemod_changed: int
    codemod_seconds: float
    codemod_report: TestReport


@dataclass(frozen=True, slots=True)
class _Candidate:
    path: str
    content: str
    attempt: int


@dataclass(slots=True)
class _Round:
    accepted: list[_Candidate] = field(default_factory=list)
    no_gain: list[_Candidate] = field(default_factory=list)  # safe, but no measurable progress alone


class Upgrade:
    """One repo, one run. Create a new instance per run."""

    def __init__(self, spec: RepoSpec, options: Options, meter: Meter, emitter: Emitter) -> None:
        options.validate()
        self._spec = spec
        self._options = options
        self._meter = meter
        self._emit = emitter.emit
        self._elapsed = emitter.elapsed
        self._llm_slots = asyncio.Semaphore(options.workers)
        self._test_slots = asyncio.Semaphore(options.test_workers)
        self._current = options.workdir / "current"
        self._attempts: dict[str, int] = {}
        self._accepted: dict[str, int] = {}  # path -> attempt that was finally kept
        self._futile: set[str] = set()  # prompts whose answer changed nothing; at temperature 0 it would again
        self._budget_hit = False
        self._trials = 0
        self._env: Env | None = None
        self._suite: frozenset[str] = frozenset()

    async def run(self) -> Scorecard:
        baseline = await self._baselines()
        self._emit("phase", name=Phase.SWARM, detail="Upgrading every remaining file in parallel")
        start = self._elapsed()
        report = baseline.codemod_report
        rounds = 0
        while rounds < self._options.max_rounds and not self._done(report):
            targets = self._targets(report, baseline.files, rounds)
            if not targets:
                break
            rounds += 1
            with telemetry.round_span(rounds, len(targets)) as span:
                before = len(report.passed_in(self._suite))
                report = await self._round(rounds, targets, report)
                span.set(leapfrog__passed_before=before, leapfrog__passed_after=len(report.passed_in(self._suite)))
        return self._finish(baseline, report, rounds, self._elapsed() - start)

    # Baselines ----------------------------------------------------------------------

    async def _baselines(self) -> _Baseline:
        work = self._options.workdir
        work.mkdir(parents=True, exist_ok=True)
        self._emit("phase", name=Phase.SETUP, detail=f"Preparing {self._spec.name}")
        repo = await workspace.resolve(self._spec.source, self._spec.ref, self._options.clones_dir)
        original = workspace.copy_tree(repo, work / "original")
        v1_env, self._env = await asyncio.gather(
            self._build_env("v1", workspace.copy_tree(original, work / "install-v1"), work / "env-v1"),
            self._build_env("v2", workspace.copy_tree(original, work / "install-v2"), work / "env-v2"),
        )

        self._emit("phase", name=Phase.BASELINE, detail="Running the suite on Pydantic v1")
        v1_run = workspace.copy_tree(original, work / "v1-run")
        with telemetry.tool("run_suite_v1", {"pydantic": "v1"}) as span:
            v1_report = await run_tests(v1_env, self._spec, v1_run, work / "scratch-v1")
            self._suite = v1_report.passed
            telemetry.tool_result(span, {"passed": len(v1_report.passed), "failed": len(v1_report.failures)})
        if not self._suite:
            raise SandboxError(
                f"No test of {self._spec.name} passes on Pydantic v1, so there is nothing to verify against. "
                "Check `install`, `pytest_args` and `pythonpath` in the spec."
            )
        self._emit("score", label="v1", passed=len(self._suite), total=len(self._suite))

        self._emit("phase", name=Phase.CODEMOD, detail="Running bump-pydantic")
        start = self._elapsed()
        workspace.copy_tree(original, self._current)
        with telemetry.tool("bump_pydantic", {"paths": list(self._spec.codemod_paths)}) as span:
            await run_bump_pydantic(self._current, self._spec.codemod_paths, work / "scratch-codemod")
            files = workspace.python_files(self._current)
            changed = sum(
                1
                for path in files
                if (original / path).is_file() and workspace.read(original, path) != workspace.read(self._current, path)
            )
            telemetry.tool_result(span, {"files_changed": changed})
        report = await self._verify(self._current, work / "scratch-codemod-tests", tool="run_suite_codemod")
        seconds = self._elapsed() - start
        passed = len(report.passed_in(self._suite))
        self._emit("score", label="codemod", passed=passed, total=len(self._suite), seconds=round(seconds, 2))
        return _Baseline(original, files, self._suite, passed, changed, seconds, report)

    # Planning -----------------------------------------------------------------------

    def _done(self, report: TestReport) -> bool:
        return self._budget_hit or report.passed_in(self._suite) == self._suite

    def _targets(self, report: TestReport, files: list[str], round_index: int) -> dict[str, str]:
        """Files to send this round, each with the failure output that points at it."""
        upgradable = frozenset(files)
        sources = {path: workspace.read(self._current, path) for path in files}
        context: dict[str, list[tuple[str, str]]] = {}
        for test_id, text in report.failures.items():
            # A suite test that fails now, or a collection error (it hides every test in its module).
            if test_id in self._suite or not _is_test(test_id):
                for path in _implicated(text, self._current, upgradable, sources):
                    context.setdefault(path, []).append((test_id, text))
        if round_index == 0:
            for path, source in sources.items():
                if migration.needs_work(source):
                    context.setdefault(path, [])
        targets: dict[str, str] = {}
        for path in sorted(context):
            if self._attempts.get(path, 0) >= self._options.max_attempts:
                continue
            if len(sources[path]) > MAX_FILE_CHARS:
                self._emit("tile", path=path, state=Tile.SKIPPED, reason="file too large for one answer")
                continue
            targets[path] = failure_context(context[path])
            self._emit("tile", path=path, state=Tile.QUEUED, attempt=self._attempts.get(path, 0))
        self._emit("plan", round=round_index + 1, files=sorted(targets))
        return targets

    # One round ----------------------------------------------------------------------

    async def _round(self, number: int, targets: dict[str, str], report: TestReport) -> TestReport:
        results = await asyncio.gather(
            *(self._work(path, failures, report, number) for path, failures in targets.items()),
            return_exceptions=True,
        )
        outcome = _Round()
        for result in results:
            if isinstance(result, BaseException):
                raise result
            if result is not None:
                kept, candidate = result
                (outcome.accepted if kept else outcome.no_gain).append(candidate)
        merged = await self._merge(number, outcome, report)
        before, after = len(report.passed_in(self._suite)), len(merged.passed_in(self._suite))
        self._emit("score", label=f"round {number}", passed=after, total=len(self._suite), gained=after - before)
        return merged

    async def _work(
        self, path: str, failures: str, report: TestReport, round_number: int = 1
    ) -> tuple[bool, _Candidate] | None:
        """Ask the model for one file, check the answer, verify it alone. None means rejected."""
        attempt = self._attempts.get(path, 0)
        self._attempts[path] = attempt + 1
        with telemetry.agent(path, attempt, round_number) as span:
            result = await self._work_traced(path, failures, report, attempt)
            if result is None:
                span.set(leapfrog__outcome="rejected")
            else:
                span.set(leapfrog__outcome="accepted" if result[0] else "no gain alone")
            return result

    async def _work_traced(
        self, path: str, failures: str, report: TestReport, attempt: int
    ) -> tuple[bool, _Candidate] | None:
        before = workspace.read(self._current, path)
        markers = migration.find_markers(before)
        content = await self._candidate(FileTask(path, before, attempt, markers, failures))
        if content is None:
            return None

        self._emit("tile", path=path, state=Tile.VERIFYING, attempt=attempt)
        with telemetry.tool("verify_candidate", {"file": path}, agent_name=telemetry.agent_name(attempt)) as span:
            trial = await self._trial({path: content})
            before_passed, after_passed = report.passed_in(self._suite), trial.passed_in(self._suite)
            broken = before_passed - after_passed
            gained = len(after_passed) - len(before_passed)
            telemetry.tool_result(
                span,
                {"suite_passed": len(after_passed), "suite": len(self._suite), "gained": gained, "broken": len(broken)},
            )
        if broken:
            self._reject(path, attempt, f"breaks {len(broken)} passing test(s)")
            return None
        candidate = _Candidate(path, content, attempt)
        if gained > 0:
            self._emit(
                "tile", path=path, state=Tile.ACCEPTED, attempt=attempt, reason=f"+{gained} tests", gained=gained
            )
            return True, candidate
        if len(migration.find_markers(content)) < len(markers):
            self._emit("tile", path=path, state=Tile.ACCEPTED, attempt=attempt, reason="fewer v1 idioms, no test lost")
            return True, candidate
        self._emit("tile", path=path, state=Tile.VERIFYING, attempt=attempt, reason="no gain alone; trying together")
        return False, candidate

    async def _candidate(self, task: FileTask) -> str | None:
        """The model's new file, checked and safe to test; None (tile marked) when there is none."""
        prompt = _digest(task, self._model_for(task))
        if prompt in self._futile:
            # Same file, same test output, same prompt as an attempt that changed nothing: a
            # deterministic model would answer the same way, so the call is skipped, not paid for.
            reason = "same prompt as an earlier attempt that changed nothing; not asked again"
            telemetry.annotate(leapfrog__skipped=reason)
            self._emit("tile", path=task.path, state=Tile.SKIPPED, attempt=task.attempt, reason=reason)
            return None
        completion = await self._ask(task)
        if completion is None:
            return None
        content, form, reason = self._check(task.path, task.attempt, task.source, completion)
        retry: FileTask | None = None
        if form == "truncated":
            # Reasoning tokens count against max_tokens: a model that thinks long runs out before it
            # writes the file. Ask again with room for what it used; the prompt is a cache hit.
            retry = replace(task, output_boost=completion.output_tokens)
        elif form == "unusable":
            # An answer with no code in it is a broken reply, not a wrong idea: ask once more, in the
            # same conversation, instead of spending one of the file's attempts.
            retry = replace(task, previous_answer=completion.text, repair=reason)
        if content is None and retry is not None:
            completion = await self._ask(retry)
            if completion is None:
                return None
            content, form, reason = self._check(task.path, task.attempt, task.source, completion)
        if content is None:
            if reason == guard.NO_CHANGE:
                self._futile.add(prompt)
            self._reject(task.path, task.attempt, reason)
        return content

    def _check(self, path: str, attempt: int, before: str, completion: Completion) -> tuple[str | None, str, str]:
        """(candidate file, answer form, reason): the file is None when the answer is not safe to test.

        The form is "truncated" (cut off at the output limit) or "unusable" (no code at all) when the
        answer is worth one more call; "file" otherwise."""
        with telemetry.tool("check_candidate", {"file": path}, agent_name=telemetry.agent_name(attempt)) as span:
            content: str | None = None
            form = "file"
            if completion.truncated:
                form, reason = "truncated", "answer was cut off at the output limit"
            else:
                content = extract_code(completion.text)
                if content is None:
                    form, reason = "unusable", "answer had no code block"
                else:
                    reason = guard.check(path, before, content).reason
            telemetry.tool_result(span, {"ok": not reason, "reason": reason, "form": form})
            if reason:
                span.fail(_error_type(reason), reason)
                return None, form, reason
            return content, form, ""

    async def _ask(self, task: FileTask) -> Completion | None:
        """The model's answer, or None (with the tile already marked) when there is none."""
        model = self._model_for(task)
        request = CompletionRequest(
            model=model,
            messages=build_messages(task),
            max_output_tokens=min(output_allowance(task.source) + task.output_boost, MAX_OUTPUT_TOKENS),
            task=task,
        )
        async with self._llm_slots:
            if self._budget_hit:
                self._emit("tile", path=task.path, state=Tile.SKIPPED, reason="spend cap reached")
                return None
            self._emit("tile", path=task.path, state=Tile.WORKING, attempt=task.attempt, model=model)
            try:
                completion = await self._meter.complete(request)
            except BudgetExceededError as exc:
                self._budget_hit = True
                self._emit("tile", path=task.path, state=Tile.SKIPPED, reason=str(exc))
                return None
            except ProviderError as exc:
                if exc.fatal:
                    raise
                self._reject(task.path, task.attempt, str(exc))
                return None
            finally:
                self._emit_usage()
        if completion.model != model:  # a router (Nexus Auto) picked the model; show which one answered
            self._emit("route", path=task.path, requested=model, model=completion.model)
        return completion

    def _model_for(self, task: FileTask) -> str:
        return self._options.model if task.attempt == 0 else self._options.escalate_model

    def _reject(self, path: str, attempt: int, reason: str) -> None:
        if path in self._accepted:  # an earlier round's change stays; this retry just added nothing
            self._emit(
                "tile", path=path, state=Tile.ACCEPTED, attempt=attempt, reason=f"earlier change kept ({reason})"
            )
            return
        self._emit("tile", path=path, state=Tile.REJECTED, attempt=attempt, reason=reason)

    # Merging ------------------------------------------------------------------------

    async def _merge(self, number: int, outcome: _Round, report: TestReport) -> TestReport:
        merged = report
        if outcome.accepted:
            merged = await self._apply_safely(number, outcome.accepted, report)
        if not outcome.no_gain:
            return merged
        joint = await self._trial(
            {candidate.path: candidate.content for candidate in outcome.no_gain}, tool="verify_together"
        )
        if merged.passed_in(self._suite) < joint.passed_in(self._suite):
            for candidate in outcome.no_gain:
                workspace.write(self._current, candidate.path, candidate.content)
                self._accept(candidate, "works together with the other changes")
            return joint
        for candidate in outcome.no_gain:
            self._reject(candidate.path, candidate.attempt, "no test gained, alone or together")
        return merged

    async def _apply_safely(self, number: int, accepted: list[_Candidate], report: TestReport) -> TestReport:
        """Merge every accepted candidate; if the combination breaks a test, back out the culprits."""
        originals = {candidate.path: workspace.read(self._current, candidate.path) for candidate in accepted}
        for candidate in accepted:
            workspace.write(self._current, candidate.path, candidate.content)
        merged = await self._verify(
            self._current, self._options.workdir / f"scratch-merge-{number}", tool="verify_merge", files=list(originals)
        )
        broken = report.passed_in(self._suite) - merged.passed_in(self._suite)
        if not broken:
            self._record(accepted)
            return merged
        culprits: set[str] = set()
        for test_id in broken:
            culprits.update(implicated_files(merged.failures.get(test_id, ""), self._current, frozenset(originals)))
        culprits = culprits or set(originals)
        kept = [candidate for candidate in accepted if candidate.path not in culprits]
        self._revert(originals, [candidate for candidate in accepted if candidate.path in culprits])
        retried = await self._verify(
            self._current,
            self._options.workdir / f"scratch-merge-{number}-retry",
            tool="verify_merge_retry",
            files=[candidate.path for candidate in kept],
        )
        if report.passed_in(self._suite) - retried.passed_in(self._suite):
            self._revert(originals, kept)
            return report
        self._record(kept)
        return retried

    def _revert(self, originals: dict[str, str], candidates: list[_Candidate]) -> None:
        for candidate in candidates:
            workspace.write(self._current, candidate.path, originals[candidate.path])
            self._reject(candidate.path, candidate.attempt, "conflicts with another file's change")

    def _accept(self, candidate: _Candidate, reason: str) -> None:
        self._emit("tile", path=candidate.path, state=Tile.ACCEPTED, attempt=candidate.attempt, reason=reason)
        self._record([candidate])

    def _record(self, candidates: list[_Candidate]) -> None:
        for candidate in candidates:
            self._accepted[candidate.path] = candidate.attempt

    # Helpers ------------------------------------------------------------------------

    async def _build_env(self, side: str, install_copy: Path, env_dir: Path) -> Env:
        with telemetry.tool("build_env", {"pydantic": side}):
            return await build_env(self._spec, side, install_copy, env_dir)

    async def _verify(
        self, root: Path, scratch: Path, *, tool: str | None = None, files: list[str] | None = None
    ) -> TestReport:
        if self._env is None:
            raise AssertionError("the v2 environment is built before any verification")  # pragma: no cover
        if tool is None:
            async with self._test_slots:
                return await run_tests(self._env, self._spec, root, scratch)
        with telemetry.tool(tool, {"files": files} if files is not None else None) as span:
            async with self._test_slots:
                result = await run_tests(self._env, self._spec, root, scratch)
            passed = len(result.passed_in(self._suite)) if self._suite else len(result.passed)
            telemetry.tool_result(span, {"suite_passed": passed, "suite": len(self._suite)})
            return result

    async def _trial(self, changes: dict[str, str], *, tool: str | None = None) -> TestReport:
        """The suite's verdict on the current repo plus `changes`, in a throwaway copy."""
        self._trials += 1
        trial = self._options.workdir / "trials" / f"t{self._trials:05d}"
        scratch = trial.with_name(trial.name + "-scratch")
        await asyncio.to_thread(workspace.copy_tree, self._current, trial)
        try:
            for path, content in changes.items():
                workspace.write(trial, path, content)
            return await self._verify(trial, scratch, tool=tool, files=sorted(changes) if tool else None)
        finally:
            await asyncio.to_thread(shutil.rmtree, trial, True)
            await asyncio.to_thread(shutil.rmtree, scratch, True)

    def _emit_usage(self) -> None:
        usage = self._meter.usage
        self._emit(
            "usage",
            calls=usage.calls,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            usd=round(usage.usd, 6),
        )

    def _finish(self, baseline: _Baseline, report: TestReport, rounds: int, swarm_seconds: float) -> Scorecard:
        passed = report.passed_in(self._suite)
        green = passed == self._suite
        patch_path: str | None = None
        if green:
            self._options.out_dir.mkdir(parents=True, exist_ok=True)
            patch = self._options.out_dir / "leapfrog.patch"
            patch.write_text(workspace.unified_diff(baseline.original, self._current, baseline.files), encoding="utf-8")
            patch_path = str(patch)
        usage = self._meter.usage
        self._emit("phase", name=Phase.DONE, detail="All tests pass" if green else "Finished with failing tests")
        return Scorecard(
            repo=self._spec.name,
            suite=len(self._suite),
            codemod_passed=baseline.codemod_passed,
            leapfrog_passed=len(passed),
            files_codemod_changed=baseline.codemod_changed,
            files_sent=len(self._attempts),
            files_accepted=len(self._accepted),
            files_escalated=sum(1 for attempt in self._accepted.values() if attempt > 0),
            rounds=rounds,
            calls=usage.calls,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            usd=round(usage.usd, 6),
            model=self._options.model,
            escalate_model=self._options.escalate_model,
            codemod_seconds=round(baseline.codemod_seconds, 2),
            swarm_seconds=round(swarm_seconds, 2),
            total_seconds=round(self._elapsed(), 2),
            green=green,
            patch=patch_path,
            stopped_by_budget=self._budget_hit,
            remaining_failures=tuple(sorted(self._suite - passed))[:REMAINING_FAILURES_SHOWN],
        )


def _implicated(text: str, root: Path, upgradable: frozenset[str], sources: dict[str, str]) -> list[str]:
    """Files named by the traceback, plus files that define a name the error message quotes."""
    found = implicated_files(text, root, upgradable)
    for name in quoted_names(text):
        pattern = re.compile(rf"\b{re.escape(name)}\b")
        holders = [path for path, source in sources.items() if pattern.search(source)]
        if len(holders) <= MAX_FILES_PER_NAME:
            found.extend(path for path in holders if path not in found)
    return found


def _digest(task: FileTask, model: str) -> str:
    """Everything that decides the model's answer: model, file, idioms and test output."""
    payload = "\0".join((model, task.path, task.source, ",".join(task.markers), task.failures))
    return hashlib.sha256(payload.encode()).hexdigest()


def _error_type(reason: str) -> str:
    """A low-cardinality error code for a rejected candidate (Sentry groups tool errors by it)."""
    for key, code in (
        ("cut off", "truncated"),
        ("no code block", "no_code_block"),
        (guard.NO_CHANGE, "no_change"),
        ("not valid Python", "syntax_error"),
        ("skip", "weakens_tests"),
        ("removes", "weakens_tests"),
    ):
        if key in reason:
            return code
    return "rejected"


def failure_context(failures: list[tuple[str, str]], limit: int = MAX_FAILURE_CONTEXT_CHARS) -> str:
    """The test output a worker sees: each distinct error once, with the other tests it breaks listed.

    One broken import or config class fails every test that touches it with the same traceback;
    sending it once per test filled the prompt with copies and clipped away the first one.
    """
    groups: dict[str, list[tuple[str, str]]] = {}
    for test_id, text in failures:
        groups.setdefault(_signature(text), []).append((test_id, text))
    blocks: list[str] = []
    for members in groups.values():
        test_id, text = members[0]
        block = f"{test_id}\n{text}"
        others = [other for other, _ in members[1:]]
        if others:
            shown = ", ".join(others[:SAME_ERROR_IDS_SHOWN]) + (", ..." if len(others) > SAME_ERROR_IDS_SHOWN else "")
            block += f"\n\nThe same error also fails {len(others)} more test(s): {shown}"
        blocks.append(block)
    return _clip("\n\n".join(blocks), limit)


def _signature(text: str) -> str:
    """The reported message plus the last `E` line (generic messages like "collection failure" need
    it), without memory addresses: equal signatures mean the same error."""
    lines = text.strip().splitlines()
    raised = next((line for line in reversed(lines) if line.startswith("E ")), "")
    return re.sub(r"0x[0-9a-fA-F]+", "0x", f"{lines[0] if lines else ''}\n{raised}")


def _is_test(test_id: str) -> bool:
    return "::" in test_id


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[-limit:]
