from pathlib import Path

import pytest

from app.repo_inspection import RepositoryInspector
from app.reproduction.outputs import route_outputs, with_output_defaults


def test_directly_imported_parser_preserves_flag_spelling(tmp_path: Path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "main.py").write_text("from params import parse\nparse()\n", encoding="utf-8")
    (src / "params.py").write_text(
        "import argparse\n"
        "def parse():\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--output-path', default='features/data.csv')\n"
        "    p.add_argument('--log', default='logs/run.json')\n"
        "    return p.parse_args()\n", encoding="utf-8",
    )
    (tmp_path / "other.py").write_text(
        "p.add_argument('--output', default='stale.csv')\n", encoding="utf-8",
    )
    repo = RepositoryInspector().inspect(repo_url="test", repository_path=tmp_path)
    args = ["python", "-u", "main.py"]
    proposed = with_output_defaults(args, "src", tmp_path, repo)
    assert route_outputs(proposed) == [
        *args, "--output-path", "/outputs/data.csv", "--log", "/outputs/run.json",
    ]
    assert len(args) == 3
    override = args + ["--output-path=mine.csv", "--log", "stdout"]
    assert with_output_defaults(override, "src", tmp_path, repo) == override
    configured = args + ["--config", "train.yaml"]
    assert with_output_defaults(configured, "src", tmp_path, repo) == configured


def test_sibling_import_and_short_alias_use_long_output_flag(tmp_path: Path):
    (tmp_path / "main.py").write_text("import params as p\np.parse()\n", encoding="utf-8")
    (tmp_path / "params.py").write_text(
        "p.add_argument('-o', '--output-file', default='results/example.vec')\n",
        encoding="utf-8",
    )
    repo = RepositoryInspector().inspect(repo_url="test", repository_path=tmp_path)
    args = ["python", "main.py"]
    assert route_outputs(with_output_defaults(args, ".", tmp_path, repo)) == [
        *args, "--output-file", "/outputs/example.vec",
    ]
    explicit = [*args, "-o", "custom.vec"]
    assert with_output_defaults(explicit, ".", tmp_path, repo) == explicit


def test_ambiguous_defaults_are_not_injected(tmp_path: Path):
    (tmp_path / "train.py").write_text(
        "p.add_argument('--output', default='one.csv')\n"
        "q.add_argument('--output', default='two.csv')\n", encoding="utf-8",
    )
    repo = RepositoryInspector().inspect(repo_url="test", repository_path=tmp_path)
    args = ["python", "train.py"]
    assert with_output_defaults(args, ".", tmp_path, repo) == args


@pytest.mark.parametrize("extra", [
    ["--output"], ["--output", "--log"], ["--log", "INFO"], ["--output", "-"],
    ["--output", "checkpoints/"], ["--output", "https://example.org/out.csv"],
    ["--output", "a.csv", "--output-path", "b.csv"], ["--log-file", "/dev/null"],
    ["--input", "data.csv"], ["-o", "a.csv"],
])
def test_ambiguous_or_unrelated_options_unchanged(extra):
    args = ["python", "train.py", *extra]
    assert route_outputs(args) == args


def test_route_uses_isolated_distinct_filenames():
    args = ["python", "run.py", "--output=../bad:a.csv", "--log-file", "logs/bad_a.csv"]
    assert route_outputs(args) == [
        "python", "run.py", "--output=/outputs/bad_a.csv", "--log-file", "/outputs/log-bad_a.csv",
    ]
    assert route_outputs(["python", "main.py", "--output", "emb/karate.emd"])[-1] == "/outputs/karate.emd"
