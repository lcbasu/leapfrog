from pathlib import Path

import pytest

from leapfrog.errors import ConfigError
from leapfrog.spec import RepoSpec, from_mapping, load_manifest


def test_defaults_install_the_repo_editable_with_pytest(tmp_path: Path):
    spec = RepoSpec(name="x", source="/x")
    assert spec.install_args("v1", tmp_path) == ["-e", str(tmp_path), "pytest"]


def test_side_specific_install_replaces_the_default(tmp_path: Path):
    spec = RepoSpec(name="x", source="/x", install=("{repo}",), install_v2=("fastapi>=0.100", "{repo}"))
    assert spec.install_args("v1", tmp_path) == [str(tmp_path), "pytest"]
    assert spec.install_args("v2", tmp_path) == ["fastapi>=0.100", str(tmp_path), "pytest"]


def test_python_path_defaults_to_src_when_present(tmp_path: Path):
    spec = RepoSpec(name="x", source="/x")
    assert spec.python_path(tmp_path) == []
    (tmp_path / "src").mkdir()
    assert spec.python_path(tmp_path) == [tmp_path / "src"]
    assert RepoSpec(name="x", source="/x", pythonpath=(".",)).python_path(tmp_path) == [tmp_path / "."]


def test_from_mapping_converts_lists_and_numbers():
    spec = from_mapping({"name": "a", "source": "s", "deselect": ["t::x"], "test_timeout_seconds": 30}, "here")
    assert spec.deselect == ("t::x",)
    assert spec.test_timeout_seconds == 30.0


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"name": "a"}, "`source` must be"),
        ({"name": "", "source": "s"}, "`name` must be"),
        ({"name": "a", "source": "s", "colour": "red"}, "unknown key"),
        ({"name": "a", "source": "s", "install": "-e ."}, "list of strings"),
        ({"name": "a", "source": "s", "test_timeout_seconds": -1}, "positive"),
        ({"name": "a", "source": "s", "ref": 3}, "must be a string"),
    ],
)
def test_from_mapping_rejects_bad_input(raw, message):
    with pytest.raises(ConfigError, match=message):
        from_mapping(raw, "here")


def test_load_manifest(tmp_path: Path):
    path = tmp_path / "repos.toml"
    path.write_text('[[repo]]\nname = "a"\nsource = "https://github.com/o/a"\nref = "abc"\n', encoding="utf-8")
    assert load_manifest(path) == [RepoSpec(name="a", source="https://github.com/o/a", ref="abc")]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not = [toml", "not valid TOML"),
        ("x = 1\n", "no \\[\\[repo\\]\\]"),
        ('[[repo]]\nname="a"\nsource="s"\n[[repo]]\nname="a"\nsource="t"\n', "repeated: a"),
    ],
)
def test_load_manifest_errors(tmp_path: Path, content, message):
    path = tmp_path / "repos.toml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_manifest(path)


def test_missing_manifest(tmp_path: Path):
    with pytest.raises(ConfigError, match="does not exist"):
        load_manifest(tmp_path / "nope.toml")


def test_bundled_benchmark_manifest_is_valid():
    specs = load_manifest(Path(__file__).parent.parent / "bench" / "repos.toml")
    assert len(specs) >= 3
    assert all(spec.ref and len(spec.ref) == 40 for spec in specs)
