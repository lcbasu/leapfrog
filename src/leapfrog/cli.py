"""leapfrog run | bench | serve."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from leapfrog import github_pr, report, telemetry, workspace
from leapfrog.bench import DEFAULT_MANIFEST, run_bench
from leapfrog.engine import DEFAULT_MAX_ATTEMPTS, DEFAULT_MAX_ROUNDS, DEFAULT_WORKERS, Options, Scorecard
from leapfrog.errors import ConfigError, LeapfrogError
from leapfrog.pricing import MODEL_PREFIX, Budget, check_open_weight
from leapfrog.providers.factory import PROVIDERS
from leapfrog.providers.fireworks import DEFAULT_MAX_RETRIES, DEFAULT_TIMEOUT_SECONDS
from leapfrog.runner import ProviderConfig, default_dirs, run_one
from leapfrog.spec import RepoSpec, load_manifest
from leapfrog.tui import TerminalView

STATE_DIR = Path(".leapfrog")
# GLM-5.3 (Z.ai): open weights at huggingface.co/zai-org/GLM-5.3, serverless on Fireworks at
# $1.40 / $4.40 per 1M tokens. Source: https://fireworks.ai/models/fireworks/glm-5p3, read 14 Dec 2026.
# Tied first among open-weight models on DeepSWE v1.1 with Kimi K3, at under a third of K3's output price.
# Retries use the same model with the failing test output; --escalate-model can point them elsewhere.
DEFAULT_MODEL = f"{MODEL_PREFIX}glm-5p3"
DEFAULT_ESCALATE_MODEL = DEFAULT_MODEL
DEFAULT_PORT = 8765
EXIT_ERROR = 2
EXIT_NOT_GREEN = 1


def _add_run_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--provider",
        choices=PROVIDERS,
        default="fake",
        help="fake: deterministic, offline, $0 (default). fireworks: real models, needs FIREWORKS_API_KEY",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"first-attempt model (default {DEFAULT_MODEL})")
    parser.add_argument(
        "--allow-router",
        action="store_true",
        help="allow --model auto (Nexus Auto); it may route to models that are not open-weight",
    )
    parser.add_argument(
        "--escalate-model",
        default=DEFAULT_ESCALATE_MODEL,
        help=f"model for retries after a failed test run (default {DEFAULT_ESCALATE_MODEL})",
    )
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="model calls in flight at once")
    parser.add_argument("--test-workers", type=int, default=None, help="test runs at once (default: CPU count)")
    parser.add_argument("--rounds", type=int, default=DEFAULT_MAX_ROUNDS, help="swarm rounds at most")
    parser.add_argument("--attempts", type=int, default=DEFAULT_MAX_ATTEMPTS, help="tries per file at most")
    parser.add_argument(
        "--max-usd", type=float, default=None, help="hard spend cap; no call that could cross it is sent"
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="seconds per model call")
    parser.add_argument("--retries", type=int, default=DEFAULT_MAX_RETRIES, help="retries per model call")
    parser.add_argument("--fake-latency", type=float, default=0.0, help=argparse.SUPPRESS)
    parser.add_argument("--state-dir", type=Path, default=STATE_DIR, help="where runs, clones and output go")
    parser.add_argument(
        "--trace-content",
        action="store_true",
        help="with SENTRY_DSN set, also record prompts and answers (repo source code) in the Sentry trace",
    )
    parser.add_argument(
        "--price-model",
        default=None,
        help="price the run's tokens at this model (default: --model); useful with --provider fake",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="leapfrog", description="Upgrade a repo from Pydantic v1 to v2, verified by its own tests."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="upgrade one repo (a local path or https://github.com/<owner>/<repo>)")
    run.add_argument("source")
    run.add_argument("--ref", default=None, help="commit or tag to pin a GitHub repo to")
    run.add_argument("--spec", type=Path, default=None, help="TOML with one [[repo]] table: install, pytest_args, ...")
    run.add_argument(
        "--open-pr",
        action="store_true",
        help="when the suite is green, open a draft pull request with the patch and a scorecard comment (uses gh)",
    )
    run.add_argument("--repo", default=None, help="owner/name for --open-pr (default: from the URL, Actions or origin)")
    run.add_argument("--base", default=None, help="base branch for --open-pr (default: the repo's default branch)")
    _add_run_options(run)

    bench = sub.add_parser("bench", help="run the benchmark repos and print the one number")
    bench.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    bench.add_argument("--only", nargs="*", default=None, help="repo names from the manifest")
    _add_run_options(bench)

    serve = sub.add_parser("serve", help="the live web view on 127.0.0.1")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--replay", type=Path, default=None, help="replay a recorded events.jsonl instead of running")
    _add_run_options(serve)
    return parser


def check_models(args: argparse.Namespace) -> None:
    """Open-weight only: refuse any model off the verified list unless the router was opted into."""
    warnings = {check_open_weight(m, allow_router=args.allow_router) for m in (args.model, args.escalate_model)}
    for warning in sorted(w for w in warnings if w):
        print(warning, file=sys.stderr)


def provider_config(args: argparse.Namespace) -> ProviderConfig:
    return ProviderConfig(
        name=args.provider,
        timeout_seconds=args.timeout,
        max_retries=args.retries,
        max_usd=args.max_usd,
        fake_latency_seconds=args.fake_latency,
    )


def options_for(args: argparse.Namespace, name: str) -> Options:
    workdir, out_dir, clones_dir = default_dirs(args.state_dir.resolve(), name)
    extra = {"test_workers": args.test_workers} if args.test_workers else {}
    return Options(
        model=args.model,
        escalate_model=args.escalate_model,
        workdir=workdir,
        out_dir=out_dir,
        clones_dir=clones_dir,
        workers=args.workers,
        max_rounds=args.rounds,
        max_attempts=args.attempts,
        **extra,
    )


def spec_for(args: argparse.Namespace) -> RepoSpec:
    if args.spec is None:
        return RepoSpec(name=workspace.repo_name(args.source), source=args.source, ref=args.ref)
    specs = load_manifest(args.spec)
    if len(specs) != 1:
        raise ConfigError(f"{args.spec} must hold exactly one [[repo]] table for `leapfrog run`.")
    spec = specs[0]
    return RepoSpec(
        **{
            **{f: getattr(spec, f) for f in spec.__dataclass_fields__},
            "source": args.source,
            "ref": args.ref or spec.ref,
        }
    )


def _print_summary(cards: list[Scorecard], args: argparse.Namespace) -> None:
    print()
    print(report.table(cards))
    print()
    print(report.headline(cards))
    billed = args.provider != "fake" and args.price_model is None
    print(report.cost_line(cards, args.price_model or args.model, billed=billed))
    if args.provider == "fake":
        print("(fake provider: tokens are estimated from characters; no API was called and nothing was spent)")


@dataclass(frozen=True, slots=True)
class _PrTarget:
    slug: str
    base_branch: str
    local_root: Path | None  # the user's checkout, when the source is a local directory


async def _pr_target(args: argparse.Namespace) -> _PrTarget:
    """Everything --open-pr needs is checked before a single model call is paid for."""
    local_root: Path | None = None
    remote: str | None = None
    if not workspace.is_github_url(args.source):
        local_root = Path(args.source).expanduser().resolve()
        if await github_pr.git_output(["rev-parse", "HEAD"], local_root) is None:
            raise ConfigError(f"--open-pr needs {args.source} to be a git checkout with at least one commit.")
        dirty = await github_pr.git_output(["status", "--porcelain", "--untracked-files=no", "--", "*.py"], local_root)
        if dirty:
            raise ConfigError(
                "--open-pr needs committed Python files: the pull request is built on HEAD, so commit or stash first."
            )
        remote = await github_pr.git_output(["remote", "get-url", "origin"], local_root)
    slug = github_pr.repo_slug(args.source, args.repo, local_root, remote)
    default_branch = await github_pr.preflight(github_pr.gh_api, slug)
    return _PrTarget(slug=slug, base_branch=args.base or default_branch, local_root=local_root)


async def _open_pr(args: argparse.Namespace, target: _PrTarget, card: Scorecard, options: Options) -> None:
    root = target.local_root or (options.clones_dir / _clone_dir_name(args.source))
    base_sha = await github_pr.git_output(["rev-parse", "HEAD"], root)
    if base_sha is None:
        raise ConfigError(f"Cannot read the commit Leapfrog ran on in {root}.")
    opened = await github_pr.open_pull_request(
        github_pr.gh_api,
        card=card,
        slug=target.slug,
        base_sha=base_sha,
        base_branch=target.base_branch,
        upgraded_root=options.workdir / "current",
        provider=args.provider,
    )
    kind = "Draft pull request" if opened.draft else "Pull request (drafts not allowed on this repo)"
    print(f"{kind}: {opened.url}")
    print(f"Scorecard: {opened.comment_url}")


def _clone_dir_name(source: str) -> str:
    owner, name = github_pr.repo_slug(source, None, None, None).split("/")
    return f"{owner}__{name}"


async def _run(args: argparse.Namespace) -> int:
    spec = spec_for(args)
    options = options_for(args, spec.name)
    target = await _pr_target(args) if args.open_pr else None
    view = TerminalView()
    try:
        card = await run_one(spec, options, provider_config(args), Budget(args.max_usd), view)
    finally:
        view.close()
    report.write_json([card], options.out_dir / "scorecard.json")
    _print_summary([card], args)
    print(f"Patch: {card.patch}" if card.patch else "No patch: the suite is not fully green, so nothing is proposed.")
    if target is not None:
        if card.green:
            await _open_pr(args, target, card, options)
        else:
            print("No pull request: Leapfrog only proposes a change when every test passes.")
    return 0 if card.green else EXIT_NOT_GREEN


async def _bench(args: argparse.Namespace) -> int:
    specs = load_manifest(args.manifest)
    if args.only:
        unknown = set(args.only) - {spec.name for spec in specs}
        if unknown:
            raise ConfigError(f"Not in {args.manifest}: {', '.join(sorted(unknown))}.")
        specs = [spec for spec in specs if spec.name in args.only]
    view = TerminalView()
    try:
        result = await run_bench(specs, lambda spec: options_for(args, spec.name), provider_config(args), view)
    finally:
        view.close()
    for name, reason in result.failures.items():
        print(f"leapfrog: {name} produced no score: {reason}", file=sys.stderr)
    if not result.cards:
        return EXIT_ERROR
    report.write_json(result.cards, args.state_dir.resolve() / "out" / "bench.json")
    _print_summary(result.cards, args)
    return EXIT_NOT_GREEN if result.failures else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    telemetry.init(record_content=args.trace_content)
    try:
        check_models(args)
        if args.command == "run":
            return asyncio.run(_run(args))
        if args.command == "bench":
            return asyncio.run(_bench(args))
        from leapfrog.web.server import serve  # noqa: PLC0415 - only `serve` needs the web module

        serve(args, port=args.port, replay=args.replay)
        return 0
    except LeapfrogError as exc:
        print(f"leapfrog: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("leapfrog: interrupted", file=sys.stderr)
        return EXIT_ERROR
    finally:
        telemetry.flush()


if __name__ == "__main__":
    sys.exit(main())
