"""Offline tests for the reviewed CPU example. No model or Docker calls."""

import json
from dataclasses import replace
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from app.studio import ndp, ndp_trial, server
from app.studio.evaluation.materials import sha256
from app.studio.evaluation.ndp_series import summary


@pytest.fixture
def sample(tmp_path, monkeypatch):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"fixture")
    case = replace(ndp.CASE, pdf_hash=sha256(pdf))
    monkeypatch.setattr(ndp, "CASE", case)
    repo = tmp_path / "repositories" / "test"
    repo.mkdir(parents=True)
    (repo / "example.py").write_bytes(b"fixture")
    archive = case.archive(tmp_path)
    archive.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(f"ndp-{case.commit}/example.py", b"fixture")
    monkeypatch.setattr(ndp_trial, "ARCHIVE_HASH", sha256(archive))
    state = {
        "sample": "ndp",
        "source": "pdf",
        "repository": case.repo_url,
        "folder": "test",
        "commit": case.commit,
        "checkpoint": "analysis",
    }
    job = SimpleNamespace(
        directory=tmp_path,
        workspace=tmp_path / "workspace",
        state=state,
        snapshot=state.copy,
        update=state.update,
        log=lambda *a, **kw: state.update(kw),
    )
    job.workspace.mkdir()
    return job, repo


@pytest.mark.parametrize(
    "change",
    [
        "paper",
        "source",
        "extra",
        "missing",
        "archive",
        "repository",
        "commit",
        "sample",
        "import",
    ],
)
def test_refuse_changes_to_reviewed_trial(sample, change):
    job, repo = sample
    ndp_trial.verify_inputs(job, job.directory, repo)
    if change == "paper":
        (job.directory / "paper.pdf").write_bytes(b"different")
    elif change == "source":
        (repo / "example.py").write_bytes(b"different")
    elif change == "extra":
        (repo / "other.py").write_bytes(b"extra")
    elif change == "missing":
        (repo / "example.py").rename(repo / "removed.py")
    elif change == "archive":
        ndp.CASE.archive(job.directory).write_bytes(b"different")
    elif change == "import":
        job.state["source"] = "import"
    else:
        job.state[change] = "different"
    with pytest.raises(ValueError):
        ndp_trial.verify_inputs(job, job.directory, repo)


def test_pause_without_engine_and_resume_without_model(sample, monkeypatch):
    job, _ = sample
    prompts = []

    def ask(_stage, _question, actions, **kwargs):
        prompts.append(actions)
        job.state.update(kwargs)
        return {"action": "approve" if "approve" in actions else "finish"}

    job.ask = ask
    ready = {"system": {"ready": False}}
    setup = SimpleNamespace(view=lambda **_: ready)
    monkeypatch.setattr(ndp_trial.cli, "DockerSandboxRunner", object, raising=False)
    ndp_trial.resume(job, job.directory, setup)
    assert job.state["checkpoint"] == "build"
    doc = json.loads(
        (job.workspace / "planning/reproduction_plan.json").read_text(encoding="utf8")
    )
    assert doc["dataset_plan"]["mode"] == "repository"
    assert prompts == [["approve"]]
    ready["system"]["ready"] = True
    ndp_trial.resume(job, job.directory, setup)
    assert prompts == [["approve"], ["build", "finish"]]
    assert "sha256:" in job.state["dockerfile"]
    assert not (job.workspace / "reproduction").exists()


def test_provenance_downloads_restricted_to_trial_run(sample):
    job, _ = sample
    folder = job.workspace / "reproduction" / "runs" / ("paper2run-" + "a" * 32)
    out = folder / "outputs"
    out.mkdir(parents=True)
    (out / "copy-003-test_mse_history.npy").write_bytes(b"mock")
    (folder / "stdout.log").write_bytes(b"mock")
    job.state.update(
        trial=True,
        ndp_check={"file": "copy-003-test_mse_history.npy"},
        result={"experiment_run": {"output_dir": str(out)}},
    )
    assert not {"ndp_mse", "ndp_stdout"} & server.outputs(job).keys()
    job.state["ndp_check"]["file"] = "../stdout.log"
    assert "ndp_mse" not in server.outputs(job)
    job.state["source"] = "import"
    assert "ndp_stdout" not in server.outputs(job)


def test_five_run_estimate_uses_sample_standard_error():
    result = summary([0.0, 1.0, 2.0, 3.0, 4.0])
    assert result["mean"] == 2
    assert result["sem"] == pytest.approx(0.5**0.5)
    with pytest.raises(ValueError):
        summary([1.0, 2.0, 3.0, 4.0])
    with pytest.raises(ValueError):
        summary([1.0, 2.0, 3.0, 4.0, float("nan")])
