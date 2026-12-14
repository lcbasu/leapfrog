import argparse
from pathlib import Path

import pytest

from leapfrog import cli
from leapfrog.cli import build_parser, main, options_for, spec_for
from leapfrog.pricing import MODEL_PREFIX, OPEN_WEIGHT_MODELS, ROUTER_WARNING
from leapfrog.providers.fireworks import API_KEY_ENV


def parse(*argv):
    return build_parser().parse_args(argv)


def test_defaults_are_offline_and_safe():
    args = parse("run", "/x")
    assert args.provider == "fake"
    assert args.model == args.escalate_model == f"{MODEL_PREFIX}glm-5p3"
    assert args.allow_router is False
    assert args.max_usd is None
    assert args.workers == 32


def test_options_and_state_folders(tmp_path: Path):
    args = parse("run", "/x", "--state-dir", str(tmp_path), "--workers", "8", "--test-workers", "3", "--rounds", "2")
    options = options_for(args, "demo")
    assert options.workdir == tmp_path.resolve() / "runs" / "demo"
    assert options.out_dir == tmp_path.resolve() / "out" / "demo"
    assert options.clones_dir == tmp_path.resolve() / "clones"
    assert (options.workers, options.test_workers, options.max_rounds) == (8, 3, 2)


def test_spec_defaults_to_the_repo_name():
    spec = spec_for(parse("run", "https://github.com/o/geojson-pydantic", "--ref", "abc"))
    assert (spec.name, spec.ref) == ("geojson-pydantic", "abc")


def test_spec_file_supplies_install_and_test_args(tmp_path: Path):
    path = tmp_path / "spec.toml"
    path.write_text('[[repo]]\nname = "x"\nsource = "ignored"\nref = "r1"\npytest_args = ["tests"]\n', encoding="utf-8")
    spec = spec_for(parse("run", "/real/source", "--spec", str(path)))
    assert (spec.source, spec.ref, spec.pytest_args) == ("/real/source", "r1", ("tests",))


def test_spec_file_must_hold_one_repo(tmp_path: Path, capsys):
    path = tmp_path / "spec.toml"
    path.write_text('[[repo]]\nname="a"\nsource="s"\n[[repo]]\nname="b"\nsource="s"\n', encoding="utf-8")
    assert main(["run", "/x", "--spec", str(path)]) == cli.EXIT_ERROR
    assert "exactly one" in capsys.readouterr().err


def test_fireworks_without_a_key_says_what_to_do(tmp_path: Path, monkeypatch, capsys, fixture_repo):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    code = main(["run", str(fixture_repo), "--provider", "fireworks", "--state-dir", str(tmp_path)])
    assert code == cli.EXIT_ERROR
    err = capsys.readouterr().err
    assert f"{API_KEY_ENV} is not set" in err
    assert "--provider fake" in err


def test_the_default_model_is_open_weight():
    assert cli.DEFAULT_MODEL in OPEN_WEIGHT_MODELS
    assert cli.DEFAULT_ESCALATE_MODEL in OPEN_WEIGHT_MODELS


@pytest.mark.parametrize(
    "case",
    [
        ("--model", "mystery", "not on the verified open-weight list"),
        ("--escalate-model", "qwen4-max", "not on the verified open-weight list"),
        ("--model", "auto", "--allow-router"),
    ],
)
def test_models_off_the_open_weight_list_fail_before_any_work(tmp_path: Path, monkeypatch, capsys, fixture_repo, case):
    flag, model, message = case
    monkeypatch.setenv(API_KEY_ENV, "fw-test")
    code = main(["run", str(fixture_repo), "--provider", "fireworks", flag, model, "--state-dir", str(tmp_path)])
    assert code == cli.EXIT_ERROR
    assert message in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


def test_the_router_is_an_explicit_opt_in_with_a_warning(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr("leapfrog.web.server.serve", lambda args, **_: seen.update(model=args.model))
    assert main(["serve", "--model", "auto", "--allow-router"]) == 0
    assert seen == {"model": "auto"}
    assert capsys.readouterr().err.count(ROUTER_WARNING) == 1


def test_bench_rejects_unknown_repo_names(tmp_path: Path, capsys):
    manifest = tmp_path / "m.toml"
    manifest.write_text('[[repo]]\nname="a"\nsource="s"\n', encoding="utf-8")
    assert main(["bench", "--manifest", str(manifest), "--only", "zzz"]) == cli.EXIT_ERROR
    assert "Not in" in capsys.readouterr().err


def test_bench_with_no_scores_fails(tmp_path: Path, capsys):
    manifest = tmp_path / "m.toml"
    manifest.write_text(f'[[repo]]\nname="a"\nsource="{tmp_path / "missing"}"\n', encoding="utf-8")
    assert main(["bench", "--manifest", str(manifest), "--state-dir", str(tmp_path)]) == cli.EXIT_ERROR
    assert "a produced no score" in capsys.readouterr().err


def test_serve_dispatches_to_the_web_module(monkeypatch):
    seen = {}

    def fake_serve(args: argparse.Namespace, *, port, replay):
        seen.update(port=port, replay=replay)

    monkeypatch.setattr("leapfrog.web.server.serve", fake_serve)
    assert main(["serve", "--port", "9999"]) == 0
    assert seen == {"port": 9999, "replay": None}


def test_interrupts_exit_cleanly(monkeypatch, capsys):
    def interrupted(coro):
        coro.close()
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.asyncio, "run", interrupted)
    assert main(["run", "/x"]) == cli.EXIT_ERROR
    assert "interrupted" in capsys.readouterr().err


def test_help_mentions_every_command(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    for command in ("run", "bench", "serve"):
        assert command in out
