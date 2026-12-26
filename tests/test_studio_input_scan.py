"""The only source inspected here is created by this fixture."""

from pathlib import Path
import pytest
from app.studio.input_scan import inspect_inputs


def script(repo: Path, name: str, source: str):
    dest = repo / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(source, encoding="utf-8")


def test_module_argument_and_multiple_splits(tmp_path):
    script(
        tmp_path,
        "src/train.py",
        """
from loaders import load_group
load_group("blue")
""",
    )
    script(
        tmp_path,
        "src/loaders.py",
        """
from pathlib import Path
def load_group(name):
    root=Path(__file__).resolve().parent.parent / "assets" / name
    for key in ["train", "valid", "test"]:
        with open(root / f"{key}.csv") as f:
            print(f.read())
    ids=(root / "indices.txt").read_text()
def other():
    open('unrelated.csv')
""",
    )
    script(tmp_path, "src/other.py", "open('never.csv')")
    result = inspect_inputs(tmp_path, ["python", "train.py"], "src")
    assert set(result.paths) == {
        f"assets/blue/{s}.csv" for s in ("train", "valid", "test")
    } | {"assets/blue/indices.txt"}
    assert result.explicit_splits == {"train", "valid", "test"}
    assert not result.unknown and not result.blocked


def test_argv_and_numpy(tmp_path):
    script(
        tmp_path,
        "cli/run.py",
        """
import argparse,os
from numpy import load
parser=argparse.ArgumentParser()
parser.add_argument("--data-dir",default="fixtures")
args=parser.parse_args()
for split in ("train","test"):
    arrays=load(os.path.join(args.data_dir,split + ".npy"))
""",
    )
    result = inspect_inputs(
        tmp_path, ["python", "-m", "cli.run", "--data-dir", "corpus"]
    )
    assert sorted(result.paths) == ["corpus/test.npy", "corpus/train.npy"]


def test_generated_and_prepared(tmp_path):
    script(
        tmp_path,
        "prepare.py",
        'from pathlib import Path\nPath("one.csv").write_text("1,2")',
    )
    script(
        tmp_path, "run.py", 'from pathlib import Path\nx=Path("one.csv").read_text()'
    )
    out = inspect_inputs(
        tmp_path, ["python", "run.py"], before=[["python", "prepare.py"]]
    )
    assert out.writable and not out.paths and out.generated == {"one.csv"}
    script(
        tmp_path,
        "simulation.py",
        "from sklearn.datasets import make_regression\nX,y=make_regression(n_samples=100)",
    )
    assert inspect_inputs(tmp_path, ["python", "simulation.py"]).synthetic


def test_entity_paths_and_separate_roots(tmp_path):
    script(
        tmp_path,
        "cli/load.py",
        """
import pandas as pd
df=pd.read_csv("../folder/example.csv",usecols=["city","year","cost"])
open("/datasets/actual.csv")
""",
    )
    out = inspect_inputs(tmp_path, ["python", "load.py"], "cli")
    assert out.expected_columns["folder/example.csv"] == ["city", "year", "cost"]
    assert set(out.paths) == {"folder/example.csv", "/datasets/actual.csv"}


@pytest.mark.parametrize(
    "path",
    ["../../outside.txt", ".env", "dataset/../.private/data.csv", "/another/data.csv"],
)
def test_forbidden_targets(tmp_path, path):
    script(tmp_path, "run.py", f"open({path!r})")
    result = inspect_inputs(tmp_path, ["python", "run.py"])
    assert result.blocked and not result.paths


def test_does_not_execute_imports(tmp_path):
    script(
        tmp_path,
        "load.py",
        "from pathlib import Path\nPath('should-never-exist.csv').write_text('1')\nopen(name)",
    )
    script(tmp_path, "entry.py", "import load")
    out = inspect_inputs(tmp_path, ["python", "entry.py"])
    assert out.unknown and not (tmp_path / "should-never-exist.csv").exists()
