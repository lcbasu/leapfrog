"""The swarm's decisions, on a fake suite: what is kept, what is rejected, when a patch is written."""

import asyncio
from pathlib import Path

import pytest
from conftest import FakeSuite, ScriptedProvider, contains, lacks, make_repo

from leapfrog import engine
from leapfrog.engine import Options, Upgrade
from leapfrog.errors import ConfigError, ProviderError, SandboxError
from leapfrog.events import Emitter
from leapfrog.meter import Meter
from leapfrog.pricing import MODEL_PREFIX, Budget
from leapfrog.spec import RepoSpec

FAST, STRONG = "auto", f"{MODEL_PREFIX}glm-5p3"
ALWAYS = lambda root: True  # noqa: E731


class Harness:
    def __init__(self, tmp_path: Path, files: dict[str, str], suite: FakeSuite, monkeypatch, codemod=None):
        self.repo = make_repo(tmp_path / "repo", files)
        self.tmp = tmp_path
        self.suite = suite
        self.events = []
        monkeypatch.setattr(engine, "build_env", suite.build_env)
        monkeypatch.setattr(engine, "run_tests", suite.run_tests)

        async def fake_codemod(root, paths, scratch):
            if codemod:
                codemod(root)

        monkeypatch.setattr(engine, "run_bump_pydantic", fake_codemod)

    def run(self, provider, *, budget=None, billed=False, **option_overrides):
        options = Options(
            model=FAST,
            escalate_model=STRONG,
            workdir=self.tmp / "work",
            out_dir=self.tmp / "out",
            clones_dir=self.tmp / "clones",
            workers=4,
            test_workers=2,
            **option_overrides,
        )
        meter = Meter(provider, budget or Budget(None), billed=billed)
        spec = RepoSpec(name="demo", source=str(self.repo))
        return asyncio.run(Upgrade(spec, options, meter, Emitter(self.events.append)).run())

    def tiles(self, path):
        return [
            (e.data["state"], e.data.get("reason", ""))
            for e in self.events
            if e.kind == "tile" and e.data["path"] == path
        ]


def test_fixes_every_file_and_writes_a_patch(tmp_path, monkeypatch):
    files = {
        "pkg/a.py": "from pydantic import BaseModel\nA.dict()\n",
        "pkg/b.py": "from pydantic import BaseModel\nB.dict()\n",
    }
    suite = FakeSuite(
        v1={"t::a": ALWAYS, "t::b": ALWAYS},
        v2={"t::a": (lacks("pkg/a.py", ".dict("), "pkg/a.py"), "t::b": (lacks("pkg/b.py", ".dict("), "pkg/b.py")},
    )
    h = Harness(tmp_path, files, suite, monkeypatch)
    provider = ScriptedProvider(
        {
            ("pkg/a.py", 0): "from pydantic import BaseModel\nA.model_dump()\n",
            ("pkg/b.py", 0): "from pydantic import BaseModel\nB.model_dump()\n",
        }
    )
    card = h.run(provider)
    assert card.green
    assert (card.suite, card.codemod_passed, card.leapfrog_passed) == (2, 0, 2)
    assert (card.files_sent, card.files_accepted, card.files_escalated, card.rounds) == (2, 2, 0, 1)
    assert card.calls == 2
    assert card.leapfrog_rate == 1.0
    assert card.codemod_rate == 0.0
    patch = Path(card.patch).read_text()
    assert "-A.dict()\n+A.model_dump()" in patch
    assert {r.model for r in provider.requests} == {FAST}
    assert h.tiles("pkg/a.py")[-1] == ("accepted", "+1 tests")
    assert [e.data["label"] for e in h.events if e.kind == "score"] == ["v1", "codemod", "round 1"]


def test_failed_first_attempt_escalates_with_the_test_output(tmp_path, monkeypatch):
    files = {"m.py": "from pydantic import BaseModel\nX.dict()\n"}
    suite = FakeSuite(v1={"t::m": ALWAYS}, v2={"t::m": (contains("m.py", "fixed"), "m.py")})
    h = Harness(tmp_path, files, suite, monkeypatch)
    provider = ScriptedProvider(
        {("m.py", 0): "from pydantic import BaseModel\nX.dict()  # tried\n", ("m.py", 1): "fixed = 1\n"}
    )
    card = h.run(provider)
    assert card.green
    assert (card.files_escalated, card.rounds) == (1, 2)
    retry = provider.requests[1]
    assert retry.model == STRONG
    assert retry.task.attempt == 1
    assert "AssertionError" in retry.task.failures
    assert ("rejected", "no test gained, alone or together") in h.tiles("m.py")


def test_a_candidate_that_breaks_a_passing_test_is_rejected(tmp_path, monkeypatch):
    files = {"a.py": "from pydantic import BaseModel\nkeep = 1\nA.dict()\n"}
    suite = FakeSuite(
        v1={"t::keep": ALWAYS, "t::fix": ALWAYS},
        v2={"t::keep": (contains("a.py", "keep"), "a.py"), "t::fix": (lacks("a.py", ".dict("), "a.py")},
    )
    h = Harness(tmp_path, files, suite, monkeypatch)
    card = h.run(ScriptedProvider({("a.py", 0): "from pydantic import BaseModel\nA.model_dump()\n"}), max_attempts=1)
    assert not card.green
    assert card.patch is None
    assert card.leapfrog_passed == 1
    assert card.remaining_failures == ("t::fix",)
    assert ("rejected", "breaks 1 passing test(s)") in h.tiles("a.py")
    assert "keep = 1" in (tmp_path / "work" / "current" / "a.py").read_text()


def test_changes_that_only_work_together_are_kept_together(tmp_path, monkeypatch):
    files = {"a.py": "from pydantic import BaseModel\nv = 1\n", "b.py": "from pydantic import BaseModel\nv = 1\n"}
    both = lambda root: "v = 2" in (root / "a.py").read_text() and "v = 2" in (root / "b.py").read_text()  # noqa: E731
    suite = FakeSuite(v1={"t::ab": ALWAYS}, v2={"t::ab": (both, "a.py")})
    h = Harness(
        tmp_path,
        files,
        suite,
        monkeypatch,
        codemod=lambda root: (root / "b.py").write_text("# TODO[pydantic]: x\nv = 1\n"),
    )
    provider = ScriptedProvider(
        {
            ("a.py", 0): "from pydantic import BaseModel\nv = 2\n",
            ("b.py", 0): "# TODO[pydantic]: x\nv = 2\n",  # keeps its marker: no progress alone
        }
    )
    card = h.run(provider)
    assert card.green
    assert card.files_accepted == 2
    assert h.tiles("b.py")[-1] == ("accepted", "works together with the other changes")


def _clash_suite(blame):
    def no_clash(root):
        return not ("model_dump" in (root / "a.py").read_text() and "model_dump" in (root / "b.py").read_text())

    return FakeSuite(
        v1={"t::a": ALWAYS, "t::b": ALWAYS, "t::clash": ALWAYS},
        v2={
            "t::a": (lacks("a.py", ".dict("), "a.py"),
            "t::b": (lacks("b.py", ".dict("), "b.py"),
            "t::clash": (no_clash, blame),
        },
    )


CLASH_FILES = {
    "a.py": "from pydantic import BaseModel\nA.dict()\n",
    "b.py": "from pydantic import BaseModel\nB.dict()\n",
}
CLASH_ANSWERS = {
    ("a.py", 0): "from pydantic import BaseModel\nA.model_dump()\n",
    ("b.py", 0): "from pydantic import BaseModel\nB.model_dump()\n",
}


def test_merge_conflicts_back_out_the_culprit(tmp_path, monkeypatch):
    h = Harness(tmp_path, CLASH_FILES, _clash_suite("b.py"), monkeypatch)
    card = h.run(ScriptedProvider(dict(CLASH_ANSWERS)), max_rounds=1)
    assert card.leapfrog_passed == 2  # t::a and t::clash; b's change had to go
    assert card.files_accepted == 1
    assert ("rejected", "conflicts with another file's change") in h.tiles("b.py")
    assert "B.dict()" in (tmp_path / "work" / "current" / "b.py").read_text()
    assert "A.model_dump()" in (tmp_path / "work" / "current" / "a.py").read_text()


def test_unattributable_merge_conflicts_revert_the_whole_round(tmp_path, monkeypatch):
    h = Harness(tmp_path, CLASH_FILES, _clash_suite("elsewhere.py"), monkeypatch)
    card = h.run(ScriptedProvider(dict(CLASH_ANSWERS)), max_rounds=1)
    assert card.leapfrog_passed == 1  # back to the codemod state
    assert card.files_accepted == 0
    assert "A.dict()" in (tmp_path / "work" / "current" / "a.py").read_text()


def test_bad_answers_are_rejected_without_running_tests(tmp_path, monkeypatch):
    files = {
        name: "from pydantic import BaseModel\nX.dict()\n"
        for name in ("syntax.py", "cut.py", "err.py", "tests/test_x.py")
    }
    suite = FakeSuite(v1={"t::x": ALWAYS}, v2={"t::x": (lambda root: False, "nowhere.py")})
    h = Harness(tmp_path, files, suite, monkeypatch)
    provider = ScriptedProvider(
        {
            ("syntax.py", 0): "def (:\n",
            ("cut.py", 0): "x = 1\n",
            ("err.py", 0): ProviderError("400: prompt too long"),
            ("tests/test_x.py", 0): "import pytest\npytest.skip('v2')\n",
        },
        truncated=frozenset({"cut.py"}),
    )
    card = h.run(provider, max_attempts=1)
    assert not card.green
    assert h.tiles("syntax.py")[-1] == ("rejected", "not valid Python (line 1)")
    assert h.tiles("cut.py")[-1] == ("rejected", "answer was cut off at the output limit")
    assert h.tiles("err.py")[-1] == ("rejected", "400: prompt too long")
    assert h.tiles("tests/test_x.py")[-1] == ("rejected", "adds a skip, xfail or no-cover mark")
    assert len(suite.runs) == 2  # v1 baseline and codemod only


def test_answers_without_code_are_rejected(tmp_path, monkeypatch):
    suite = FakeSuite(v1={"t::x": ALWAYS}, v2={"t::x": (lambda root: False, "a.py")})
    h = Harness(tmp_path, {"a.py": "from pydantic import BaseModel\nA.dict()\n"}, suite, monkeypatch)

    class Chatty(ScriptedProvider):
        async def complete(self, request):
            completion = await super().complete(request)
            return type(completion)("Sorry, I can't.", completion.model, 1, 1)

    h.run(Chatty(), max_attempts=1)
    assert h.tiles("a.py")[-1] == ("rejected", "answer had no code block")


def test_fatal_provider_errors_stop_the_run(tmp_path, monkeypatch):
    suite = FakeSuite(v1={"t::x": ALWAYS}, v2={"t::x": (lambda root: False, "a.py")})
    h = Harness(tmp_path, {"a.py": "from pydantic import BaseModel\nA.dict()\n"}, suite, monkeypatch)
    with pytest.raises(ProviderError, match="bad key"):
        h.run(ScriptedProvider({("a.py", 0): ProviderError("bad key", fatal=True)}))


def test_the_spend_cap_stops_new_calls_and_is_reported(tmp_path, monkeypatch):
    files = {f"m{i}.py": "from pydantic import BaseModel\nX.dict()\n" for i in range(3)}
    suite = FakeSuite(v1={"t::x": ALWAYS}, v2={"t::x": (lambda root: False, "m0.py")})
    h = Harness(tmp_path, files, suite, monkeypatch)
    card = h.run(ScriptedProvider(), budget=Budget(0.0000001), billed=True)
    assert card.stopped_by_budget
    assert card.calls == 0
    assert card.rounds == 1
    assert all(h.tiles(f"m{i}.py")[-1][0] == "skipped" for i in range(3))


def test_huge_files_are_skipped_not_truncated(tmp_path, monkeypatch):
    big = "from pydantic import BaseModel\nX.dict()\n" + "# pad\n" * 20_000
    suite = FakeSuite(v1={"t::x": ALWAYS}, v2={"t::x": (lambda root: False, "big.py")})
    h = Harness(tmp_path, {"big.py": big}, suite, monkeypatch)
    provider = ScriptedProvider()
    card = h.run(provider)
    assert provider.requests == []
    assert h.tiles("big.py") == [("skipped", "file too large for one answer")]
    assert card.files_sent == 0


def test_a_retry_that_adds_nothing_keeps_the_earlier_change(tmp_path, monkeypatch):
    files = {
        "a.py": "from pydantic import BaseModel\nA.dict()\n",
        "money.py": "class M:\n    def __get_validators__(cls): ...\n",
    }
    suite = FakeSuite(
        v1={"t::x": ALWAYS},
        v2={
            "t::x": (
                lambda root: "__get_validators__" not in (root / "money.py").read_text(),
                "a.py",
                "`__get_validators__` is deprecated",
            )
        },
    )
    h = Harness(tmp_path, files, suite, monkeypatch)
    provider = ScriptedProvider(
        {
            ("a.py", 0): "from pydantic import BaseModel\nA.model_dump()\n",
            ("money.py", 1): "class M:\n    def __get_pydantic_core_schema__(cls, s, h): ...\n",
        }
    )
    card = h.run(provider)
    assert card.green
    assert h.tiles("a.py")[-1] == ("accepted", "earlier change kept (no change)")


def test_nothing_passing_on_v1_is_an_error(tmp_path, monkeypatch):
    suite = FakeSuite(v1={"t::x": lambda root: False}, v2={})
    h = Harness(tmp_path, {"a.py": ""}, suite, monkeypatch)
    with pytest.raises(SandboxError, match="No test of demo passes on Pydantic v1"):
        h.run(ScriptedProvider())


def test_already_green_after_the_codemod_sends_nothing(tmp_path, monkeypatch):
    suite = FakeSuite(v1={"t::x": ALWAYS}, v2={"t::x": (ALWAYS, "a.py")})
    h = Harness(tmp_path, {"a.py": "from pydantic import BaseModel\nA.dict()\n"}, suite, monkeypatch)
    provider = ScriptedProvider()
    card = h.run(provider)
    assert card.green
    assert (card.rounds, provider.requests) == (0, [])


@pytest.mark.parametrize("field", ["workers", "test_workers", "max_rounds", "max_attempts"])
def test_options_must_be_positive(tmp_path, field):
    options = Options(
        model=FAST, escalate_model=STRONG, workdir=tmp_path, out_dir=tmp_path, clones_dir=tmp_path, **{field: 0}
    )
    with pytest.raises(ConfigError, match="at least 1"):
        options.validate()


def test_repeated_errors_reach_the_model_once_with_the_other_tests_listed():
    same = "TypeError: '_ConfigMetaclass' object is not iterable\nTraceback ...\nE   TypeError: not iterable"
    context = engine.failure_context(
        [("t::a", same), ("t::b", same.replace("Traceback ...", "Traceback (b) ...")), ("t::c", "ValueError: x")]
    )
    assert context.count("_ConfigMetaclass") == 1
    assert "The same error also fails 1 more test(s): t::b" in context
    assert "t::c\nValueError: x" in context
    many = engine.failure_context([(f"t::{i}", same) for i in range(12)])
    assert "11 more test(s)" in many
    assert many.endswith(", ...")


def test_a_cut_off_answer_is_asked_again_with_room_for_the_reasoning(tmp_path, monkeypatch):
    files = {"m.py": "from pydantic import BaseModel\nX.dict()\n"}
    suite = FakeSuite(v1={"t::m": ALWAYS}, v2={"t::m": (lacks("m.py", ".dict("), "m.py")})
    h = Harness(tmp_path, files, suite, monkeypatch)

    class ThinksTooLong(ScriptedProvider):
        async def complete(self, request):
            completion = await super().complete(request)
            if len(self.requests) == 1:
                return type(completion)("", completion.model, 100, request.max_output_tokens, truncated=True)
            return completion

    provider = ThinksTooLong({("m.py", 0): "from pydantic import BaseModel\nX.model_dump()\n"})
    card = h.run(provider)
    assert card.green
    first, second = provider.requests
    assert second.task.attempt == 0  # the same attempt, not a retry round
    assert second.max_output_tokens == first.max_output_tokens * 2


def test_an_answer_without_code_gets_one_repair_turn_in_the_same_conversation(tmp_path, monkeypatch):
    files = {"m.py": "from pydantic import BaseModel\nX.dict()\n"}
    suite = FakeSuite(v1={"t::m": ALWAYS}, v2={"t::m": (lacks("m.py", ".dict("), "m.py")})
    h = Harness(tmp_path, files, suite, monkeypatch)

    class ChattyOnce(ScriptedProvider):
        async def complete(self, request):
            completion = await super().complete(request)
            if len(self.requests) == 1:
                return type(completion)("Sure! Here is what I would change.", completion.model, 10, 10)
            return completion

    provider = ChattyOnce({("m.py", 0): "from pydantic import BaseModel\nX.model_dump()\n"})
    assert h.run(provider).green
    repair = provider.requests[1]
    assert [m.role for m in repair.messages] == ["system", "user", "assistant", "user"]
    assert repair.messages[2].content == "Sure! Here is what I would change."
    assert "answer had no code block" in repair.messages[3].content
    assert repair.messages[:2] == provider.requests[0].messages  # same prefix: a prompt-cache hit


def test_a_retry_with_the_same_prompt_as_a_futile_attempt_is_not_paid_for(tmp_path, monkeypatch):
    files = {"m.py": "from pydantic import BaseModel\nX.dict()\n"}
    suite = FakeSuite(v1={"t::m": ALWAYS}, v2={"t::m": (contains("m.py", "fixed"), "m.py")})
    h = Harness(tmp_path, files, suite, monkeypatch)
    provider = ScriptedProvider()  # every answer is the file unchanged
    card = h.run(provider, max_attempts=3)
    assert not card.green
    # Attempt 0 (FAST) and attempt 1 (STRONG, a different model) are asked; attempt 2 would send
    # STRONG the exact prompt that just changed nothing, so it is skipped.
    assert [(r.task.attempt, r.model) for r in provider.requests] == [(0, FAST), (1, STRONG)]
    assert ("skipped", "same prompt as an earlier attempt that changed nothing; not asked again") in h.tiles("m.py")
