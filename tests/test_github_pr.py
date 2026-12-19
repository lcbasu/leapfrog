import asyncio
import base64
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from leapfrog import cli, github_pr
from leapfrog.engine import Scorecard
from leapfrog.github_pr import (
    GitHubError,
    changed_files,
    open_pull_request,
    preflight,
    repo_slug,
    scorecard_markdown,
)

PATCH = (
    "diff --git a/pkg/models.py b/pkg/models.py\n--- a/pkg/models.py\n+++ b/pkg/models.py\n@@ -1 +1 @@\n-a\n+b\n"
    "diff --git a/run.py b/run.py\n--- a/run.py\n+++ b/run.py\n@@ -1 +1 @@\n-a\n+b\n"
)


def card(tmp_path: Path, *, green: bool = True) -> Scorecard:
    patch = tmp_path / "leapfrog.patch"
    patch.write_text(PATCH, encoding="utf-8")
    return Scorecard(
        repo="demo",
        suite=10,
        codemod_passed=2,
        leapfrog_passed=10 if green else 8,
        files_codemod_changed=1,
        files_sent=3,
        files_accepted=2,
        files_escalated=1,
        rounds=2,
        calls=4,
        input_tokens=1234,
        output_tokens=567,
        usd=0.0123,
        model="accounts/fireworks/models/glm-5p3",
        escalate_model="accounts/fireworks/models/glm-5p3",
        codemod_seconds=1.5,
        swarm_seconds=3.25,
        total_seconds=6.0,
        green=green,
        patch=str(patch) if green else None,
        stopped_by_budget=False,
        remaining_failures=(),
    )


class FakeGitHub:
    def __init__(self, *, refuse_draft: bool = False, missing_commit: bool = False, push: bool = True) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.refuse_draft = refuse_draft
        self.missing_commit = missing_commit
        self.push = push

    async def __call__(self, method: str, path: str, payload: dict | None):  # noqa: PLR0911 - one branch per endpoint
        self.calls.append((method, path, payload))
        if path == "repos/o/r":
            return {"default_branch": "main", "permissions": {"push": self.push}}
        if "/git/commits/" in path:
            if self.missing_commit:
                raise GitHubError("Not Found", status=404)
            return {"sha": path.rsplit("/", 1)[1], "tree": {"sha": "basetree"}}
        if path.endswith("/git/blobs"):
            return {"sha": f"blob{len(self.calls)}"}
        if path.endswith("/git/trees"):
            return {"sha": "newtree"}
        if path.endswith("/git/commits"):
            return {"sha": "newcommit"}
        if path.endswith("/git/refs"):
            return {"ref": payload["ref"]}
        if path.endswith("/pulls"):
            if self.refuse_draft and payload["draft"]:
                raise GitHubError("GitHub refused: Draft pull requests are not supported in this repository.")
            return {"number": 7, "html_url": "https://github.com/o/r/pull/7"}
        if path.endswith("/comments"):
            return {"html_url": "https://github.com/o/r/pull/7#issuecomment-1"}
        raise AssertionError(path)


def upgraded(tmp_path: Path) -> Path:
    root = tmp_path / "current"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "models.py").write_text("new models\n", encoding="utf-8")
    (root / "run.py").write_text("new run\n", encoding="utf-8")
    (root / "run.py").chmod(0o755)
    return root


def run(coro):
    return asyncio.run(coro)


def test_changed_files_come_from_the_patch_headers():
    assert changed_files(PATCH) == ["pkg/models.py", "run.py"]


def test_opens_a_draft_on_the_exact_base_commit_and_comments_the_scorecard(tmp_path: Path):
    gh = FakeGitHub()
    opened = run(
        open_pull_request(
            gh,
            card=card(tmp_path),
            slug="o/r",
            base_sha="abc123",
            base_branch="main",
            upgraded_root=upgraded(tmp_path),
            provider="fireworks",
            now=datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC),
        )
    )
    assert opened.url == "https://github.com/o/r/pull/7"
    assert opened.draft is True
    assert opened.branch == "leapfrog/pydantic-v2-20261219-100000"
    by_path = {path: payload for _, path, payload in gh.calls}
    blobs = [payload for _, path, payload in gh.calls if path.endswith("/git/blobs")]
    assert base64.b64decode(blobs[0]["content"]) == b"new models\n"
    tree = by_path["repos/o/r/git/trees"]
    assert tree["base_tree"] == "basetree"
    assert [(e["path"], e["mode"]) for e in tree["tree"]] == [("pkg/models.py", "100644"), ("run.py", "100755")]
    assert by_path["repos/o/r/git/commits"]["parents"] == ["abc123"]
    assert by_path["repos/o/r/git/refs"] == {
        "ref": "refs/heads/leapfrog/pydantic-v2-20261219-100000",
        "sha": "newcommit",
    }
    pull = by_path["repos/o/r/pulls"]
    assert pull["draft"] is True
    assert (pull["head"], pull["base"]) == ("leapfrog/pydantic-v2-20261219-100000", "main")
    comment = by_path["repos/o/r/issues/7/comments"]["body"]
    assert "10 / 10" in comment
    assert "2 / 10 (20.0%)" in comment
    assert "$0.0123" in comment
    assert "**Files changed:** 2" in comment


def test_falls_back_to_a_marked_normal_pr_when_drafts_are_not_allowed(tmp_path: Path):
    gh = FakeGitHub(refuse_draft=True)
    opened = run(
        open_pull_request(
            gh,
            card=card(tmp_path),
            slug="o/r",
            base_sha="abc",
            base_branch="main",
            upgraded_root=upgraded(tmp_path),
            provider="fake",
        )
    )
    assert opened.draft is False
    last_pull = [payload for _, path, payload in gh.calls if path.endswith("/pulls")][-1]
    assert last_pull["title"].startswith("[Draft]")


def test_never_opens_a_pr_for_a_red_run(tmp_path: Path):
    gh = FakeGitHub()
    with pytest.raises(GitHubError, match="not fully green"):
        run(
            open_pull_request(
                gh,
                card=card(tmp_path, green=False),
                slug="o/r",
                base_sha="abc",
                base_branch="main",
                upgraded_root=tmp_path,
                provider="fake",
            )
        )
    assert gh.calls == []


def test_an_unpushed_base_commit_says_push_first(tmp_path: Path):
    with pytest.raises(GitHubError, match="Push it first"):
        run(
            open_pull_request(
                FakeGitHub(missing_commit=True),
                card=card(tmp_path),
                slug="o/r",
                base_sha="abc",
                base_branch="main",
                upgraded_root=upgraded(tmp_path),
                provider="fake",
            )
        )


def test_preflight_returns_the_default_branch_and_needs_push(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert run(preflight(FakeGitHub(), "o/r")) == "main"
    with pytest.raises(GitHubError, match="cannot push"):
        run(preflight(FakeGitHub(push=False), "o/r"))


def test_repo_slug_sources(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert repo_slug("https://github.com/a/b", None, None, None) == "a/b"
    assert repo_slug("/x", "c/d", None, None) == "c/d"
    assert repo_slug("/x", None, tmp_path, "git@github.com:e/f.git") == "e/f"
    assert repo_slug("/x", None, tmp_path, "https://github.com/g/h.git") == "g/h"
    monkeypatch.setenv("GITHUB_REPOSITORY", "act/repo")
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    assert repo_slug(str(tmp_path), None, tmp_path, None) == "act/repo"
    with pytest.raises(GitHubError, match="owner/name"):
        repo_slug("/x", "nope", None, None)
    with pytest.raises(GitHubError, match="--repo"):
        repo_slug("/x", None, tmp_path.parent, "https://gitlab.com/x/y")


def test_fake_provider_comment_says_nothing_was_spent(tmp_path: Path):
    text = scorecard_markdown(card(tmp_path), ["a.py"], "fake")
    assert "$0 (offline fake model" in text


def test_gh_api_reports_a_missing_cli(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(GitHubError, match="install gh"):
        run(github_pr.gh_api("GET", "repos/o/r"))


def test_gh_api_parses_success_and_failure(tmp_path: Path, monkeypatch):
    fake = tmp_path / "gh"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *fail*) echo \'{"message":"Validation Failed","errors":[{"message":"bad"}]}\'; echo "HTTP 422" >&2; exit 1;;\n'
        "  *) cat; ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert run(github_pr.gh_api("POST", "repos/o/r/ok", {"x": 1})) == {"x": 1}
    with pytest.raises(GitHubError, match="Validation Failed bad") as info:
        run(github_pr.gh_api("POST", "repos/o/r/fail", {"x": 1}))
    assert info.value.status == 422


def test_open_pr_on_a_dirty_checkout_stops_before_any_model_call(tmp_path: Path, capsys, fixture_repo):
    import shutil
    import subprocess

    repo = tmp_path / "repo"
    shutil.copytree(fixture_repo, repo)
    for args in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    next(repo.rglob("models.py")).write_text("changed = 1\n", encoding="utf-8")
    code = cli.main(["run", str(repo), "--open-pr", "--state-dir", str(tmp_path / "state")])
    assert code == cli.EXIT_ERROR
    assert "commit or stash" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


def test_preflight_trusts_the_workflow_permissions_in_actions(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert run(preflight(FakeGitHub(push=False), "o/r")) == "main"
