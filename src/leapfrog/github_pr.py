"""Open a draft pull request with Leapfrog's patch and its scorecard.

Everything goes through the GitHub REST API via the `gh` CLI, so one code path works on a
laptop (the user's existing `gh auth login`) and in GitHub Actions (`GH_TOKEN=${{ github.token }}`).
No git credentials or push access to a working tree are needed: the commit is built from blobs
on top of the exact commit the run started from, so the pull request diff is exactly the patch.

A pull request is opened only for a green run: the patch is gated on the whole suite passing,
and a pull request without a patch would ask a reviewer to trust an unverified change.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leapfrog import procs
from leapfrog.engine import Scorecard
from leapfrog.errors import LeapfrogError
from leapfrog.report import pct
from leapfrog.workspace import GITHUB_URL

GH_TIMEOUT_SECONDS = 120.0
GIT_TIMEOUT_SECONDS = 60.0
REMOTE_URL = re.compile(r"github\.com[:/](?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$")
SLUG = re.compile(r"^[\w.-]+/[\w.-]+$")
DIFF_HEADER = re.compile(r"^diff --git a/(?P<path>.+) b/(?P=path)$", re.MULTILINE)
MODE_FILE = "100644"
MODE_EXECUTABLE = "100755"
DRAFT_UNSUPPORTED = "draft pull requests are not supported"
PR_TITLE = "Upgrade to Pydantic v2 (Leapfrog)"

# (method, path, payload) -> parsed JSON response. Raises GitHubError on any non-2xx.
Api = Callable[[str, str, dict[str, Any] | None], Awaitable[Any]]


class GitHubError(LeapfrogError):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class OpenedPullRequest:
    url: str
    number: int
    branch: str
    draft: bool
    comment_url: str


async def gh_api(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    """`gh api` with the JSON payload on stdin. Uses the caller's gh auth or GH_TOKEN as is."""
    args = ["gh", "api", "--method", method, "-H", "Accept: application/vnd.github+json", path]
    if payload is not None:
        args += ["--input", "-"]
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=dict(os.environ),
        )
    except FileNotFoundError as exc:
        raise GitHubError("--open-pr needs the GitHub CLI: install gh and run `gh auth login`.") from exc
    stdin = json.dumps(payload).encode() if payload is not None else None
    try:
        out, err = await asyncio.wait_for(process.communicate(stdin), timeout=GH_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        process.kill()
        raise GitHubError(f"gh api {method} {path} timed out after {GH_TIMEOUT_SECONDS:.0f} s.") from exc
    text = out.decode(errors="replace")
    if process.returncode != 0:
        status = _status_from(err.decode(errors="replace"))
        detail = _message_from(text) or err.decode(errors="replace").strip()[-300:]
        raise GitHubError(f"GitHub refused {method} {path}: {detail}", status=status)
    return json.loads(text) if text.strip() else None


def _status_from(stderr: str) -> int | None:
    match = re.search(r"HTTP (\d{3})", stderr)
    return int(match.group(1)) if match else None


def _message_from(body: str) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    errors = data.get("errors") or []
    extra = "; ".join(str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors)
    return " ".join(part for part in (str(data.get("message", "")), extra) if part)


def repo_slug(source: str, explicit: str | None, local_root: Path | None, remote_url: str | None) -> str:
    """owner/repo: --repo, else the GitHub URL, else GITHUB_REPOSITORY (Actions), else the origin remote."""
    if explicit:
        if not SLUG.match(explicit):
            raise GitHubError(f"--repo {explicit!r} is not owner/name.")
        return explicit
    match = GITHUB_URL.match(source)
    if match:
        return f"{match['owner']}/{match['repo']}"
    in_actions = os.environ.get("GITHUB_REPOSITORY")
    if in_actions and local_root is not None and os.environ.get("GITHUB_WORKSPACE"):
        workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
        if local_root == workspace or workspace in local_root.parents:
            return in_actions
    if remote_url:
        remote = REMOTE_URL.search(remote_url.strip())
        if remote:
            return f"{remote['owner']}/{remote['repo']}"
    raise GitHubError("Cannot tell which GitHub repo to open the pull request on. Pass --repo owner/name.")


async def git_output(args: list[str], cwd: Path) -> str | None:
    """stdout of a git command, or None when it fails (not a repo, no remote)."""
    result = await procs.run(["git", *args], cwd=cwd, timeout_seconds=GIT_TIMEOUT_SECONDS, env=procs.scrubbed_env())
    return result.output.strip() if result.code == 0 else None


def changed_files(patch: str) -> list[str]:
    return [match["path"] for match in DIFF_HEADER.finditer(patch)]


async def preflight(api: Api, slug: str) -> str:
    """Before any model call: the repo exists, this token can write to it. Returns the default branch."""
    repo = await api("GET", f"repos/{slug}", None)
    permissions = repo.get("permissions") if isinstance(repo, dict) else None
    # GITHUB_TOKEN reports push: false here even with `contents: write`; the workflow's own
    # `permissions:` block is the check there, and a missing grant fails with GitHub's message.
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    if not in_actions and isinstance(permissions, dict) and not permissions.get("push", False):
        raise GitHubError(f"This GitHub login cannot push to {slug}, so it cannot open a pull request there.")
    return str(repo["default_branch"])


def scorecard_markdown(card: Scorecard, files: list[str], provider: str) -> str:
    """The comment: tests before and after, files changed, cost and time, and how it was checked."""
    suite = card.suite
    retries = f"; {card.files_escalated} needed a retry with the test output" if card.files_escalated else ""
    spend = (
        "$0 (offline fake model; tokens estimated)" if provider == "fake" else f"${card.usd:.4f} (hard cap enforced)"
    )
    file_list = "\n".join(f"- `{path}`" for path in files)
    auto = " (Fireworks Nexus Auto: a model picked per call)" if card.model == "auto" else ""
    return (
        "### Leapfrog scorecard\n\n"
        "| Stage | Tests passing |\n|---|---|\n"
        f"| Before: Pydantic v1 (the suite) | {suite} / {suite} |\n"
        f"| Official codemod alone (bump-pydantic, Pydantic v2) | {card.codemod_passed} / {suite} "
        f"({pct(card.codemod_rate)}) |\n"
        f"| **After Leapfrog (Pydantic v2)** | **{card.leapfrog_passed} / {suite} ({pct(card.leapfrog_rate)})** |\n\n"
        f"**Files changed:** {len(files)} (the swarm kept {card.files_accepted} of {card.files_sent} files it "
        f"worked on{retries}; the codemod touched {card.files_codemod_changed})\n\n"
        f"**Cost:** {spend} · {card.calls} model calls · {card.input_tokens:,} input + "
        f"{card.output_tokens:,} output tokens · model `{card.model}`{auto}\n\n"
        f"**Time:** {card.total_seconds:.1f} s end to end (codemod {card.codemod_seconds:.1f} s, "
        f"swarm {card.swarm_seconds:.1f} s, {card.rounds} round{'s' if card.rounds != 1 else ''})\n\n"
        "**How it was checked:** every test that passed on Pydantic v1 passes on v2 in a fresh virtualenv. "
        "No change was kept that skips, deletes or weakens a test; each was tested on its own private copy "
        "of the repo first.\n\n"
        f"<details><summary>Changed files</summary>\n\n{file_list}\n\n</details>\n\n"
        "_Opened as a draft by [Leapfrog](https://github.com/lcbasu/leapfrog). Review before merging._\n"
    )


def pr_body(card: Scorecard) -> str:
    return (
        "Leapfrog ran the official `bump-pydantic` codemod, then upgraded every file that still needed work "
        "in parallel, keeping only changes this repo's own tests accepted.\n\n"
        f"**{card.leapfrog_passed} of {card.suite}** tests that passed on Pydantic v1 now pass on v2 "
        f"(codemod alone: {card.codemod_passed} of {card.suite}). The full scorecard is in the first comment.\n"
    )


async def open_pull_request(
    api: Api,
    *,
    card: Scorecard,
    slug: str,
    base_sha: str,
    base_branch: str,
    upgraded_root: Path,
    provider: str,
    now: datetime | None = None,
) -> OpenedPullRequest:
    """Commit the patched files on a new branch from `base_sha`, open a draft PR, comment the scorecard."""
    if not card.green or card.patch is None:
        raise GitHubError("No pull request: the suite is not fully green, so there is no patch to propose.")
    files = changed_files(Path(card.patch).read_text(encoding="utf-8"))
    if not files:
        raise GitHubError("No pull request: the patch changes no files.")
    try:
        base = await api("GET", f"repos/{slug}/git/commits/{base_sha}", None)
    except GitHubError as exc:
        raise GitHubError(
            f"Commit {base_sha[:12]} is not on GitHub ({slug}). Push it first, then rerun with --open-pr."
        ) from exc
    entries = []
    for path in files:
        local = upgraded_root / path
        content = base64.b64encode(local.read_bytes()).decode()
        blob = await api("POST", f"repos/{slug}/git/blobs", {"content": content, "encoding": "base64"})
        executable = bool(local.stat().st_mode & stat.S_IXUSR)
        entries.append(
            {"path": path, "mode": MODE_EXECUTABLE if executable else MODE_FILE, "type": "blob", "sha": blob["sha"]}
        )
    tree = await api("POST", f"repos/{slug}/git/trees", {"base_tree": base["tree"]["sha"], "tree": entries})
    message = (
        f"Upgrade to Pydantic v2 with Leapfrog\n\n{card.leapfrog_passed}/{card.suite} tests pass on Pydantic v2 "
        f"(codemod alone: {card.codemod_passed}/{card.suite}). {len(files)} files changed."
    )
    commit = await api(
        "POST", f"repos/{slug}/git/commits", {"message": message, "tree": tree["sha"], "parents": [base_sha]}
    )
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")
    branch = f"leapfrog/pydantic-v2-{stamp}"
    await api("POST", f"repos/{slug}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
    request = {"title": PR_TITLE, "head": branch, "base": base_branch, "body": pr_body(card), "draft": True}
    draft = True
    try:
        pull = await api("POST", f"repos/{slug}/pulls", request)
    except GitHubError as exc:
        if DRAFT_UNSUPPORTED not in str(exc).lower():
            raise
        # Private repos on free plans cannot hold drafts; open a normal one, marked in the title.
        draft = False
        pull = await api("POST", f"repos/{slug}/pulls", {**request, "draft": False, "title": f"[Draft] {PR_TITLE}"})
    comment = await api(
        "POST", f"repos/{slug}/issues/{pull['number']}/comments", {"body": scorecard_markdown(card, files, provider)}
    )
    return OpenedPullRequest(
        url=str(pull["html_url"]),
        number=int(pull["number"]),
        branch=branch,
        draft=draft,
        comment_url=str(comment["html_url"]),
    )
