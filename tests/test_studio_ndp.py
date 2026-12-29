"""Synthetic arrays, never training output."""

import struct
from types import SimpleNamespace

import pytest

from app.studio.evaluation import ndp

ARGS = [
    "python",
    "-m",
    "main.1d_regression",
    "--model",
    "ndp",
    "--data",
    "sine",
    "--epochs",
    "2",
]


def history(numbers):
    header = repr(
        {"descr": "<f8", "fortran_order": False, "shape": (len(numbers),)}
    ).encode()
    header = header.ljust(117) + b"\n"
    return (
        b"\x93NUMPY\x01\x00"
        + len(header).to_bytes(2, "little")
        + header
        + struct.pack("<" + "d" * len(numbers), *numbers)
    )


def run(tmp_path, numbers):
    folder = tmp_path / "outputs"
    folder.mkdir()
    (folder / "copy-003-test_mse_history.npy").write_bytes(history(numbers))
    job = SimpleNamespace(
        state={"repository": ndp.CASE.repo_url, "commit": ndp.CASE.commit},
        workspace=tmp_path,
    )
    result = SimpleNamespace(status="success", exit_code=0, output_dir=str(folder))
    return job, result


def test_exact_task_and_current_output(tmp_path):
    job, result = run(tmp_path, [0.9, 0.8])
    check = ndp.evidence(job, ARGS, result)
    assert check["mse"] == 0.8 and check["epochs"] == 2 and check["target"] == 0.0209
    assert ndp.evidence(job, ARGS + ["--data", "sine"], result) is None
    assert ndp.evidence(job, ARGS[:4] + ["np"] + ARGS[5:], result) is None
    assert ndp.evidence(job, ARGS[:6] + ["linear"] + ARGS[7:], result) is None
    job.state["commit"] = "different"
    assert ndp.evidence(job, ARGS, result) is None


@pytest.mark.parametrize(
    "numbers", [[0.8], [0.8, -1.0], [0.8, float("nan")], [float("inf"), 0.8]]
)
def test_invalid_series_never_used(tmp_path, numbers):
    job, result = run(tmp_path, numbers)
    assert "issue" in ndp.evidence(job, ARGS, result)


def test_ambiguous_or_external_output_never_used(tmp_path):
    job, result = run(tmp_path, [0.9, 0.8])
    (tmp_path / "outputs/test_mse_history.npy").write_bytes(history([0.9, 0.7]))
    assert "issue" in ndp.evidence(job, ARGS, result)
    result.output_dir = str(tmp_path.parent)
    assert "issue" in ndp.evidence(job, ARGS, result)
    result.exit_code = 1
    assert "issue" in ndp.evidence(job, ARGS, result)
