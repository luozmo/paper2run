"""Synthetic fixtures exercise the import boundary without Docker or model calls."""

import csv
import hashlib
import json
import struct
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pytest

from app.studio.evaluation import ndp, ndp_trial
from app.studio.evaluation import ndp_report, ndp_series
from app.studio.evaluation.materials import sha256
from app.studio.evaluation.series_evidence import publish, verify_trial
from app.studio.jobs import Job, save_json

IMAGE = "sha256:" + "a" * 64
KEY = "d" * 16
TAG = f"paper2run-{KEY}:latest"


def _array(path, values):
    header = (
        f"{{'descr': '<f8', 'fortran_order': False, 'shape': ({len(values)},), }}"
    ).encode().ljust(117) + b"\n"
    path.write_bytes(
        b"\x93NUMPY\x01\x00"
        + struct.pack("<H", len(header))
        + header
        + struct.pack(f"<{len(values)}d", *values)
    )


def _run(workspace, seed=None):
    directory = workspace / "reproduction" / "runs" / ("paper2run-" + "f" * 32)
    out = directory / "outputs"
    out.mkdir(parents=True)
    command = list(ndp_trial.COMMAND)
    lines = ["cpu", "Loading Data", "Parameters = [28932]", "Training"]
    if seed is None:
        lines.append("Epoch 0")
        values = [0.25]
    else:
        command = ["python", "-c", ndp_series.MEASURE, str(seed)]
        values = [(seed + 1) / (20 + i) for i in range(30)]
        epochs = []
        for i, value in enumerate(values, 1):
            lines += [f"Epoch {i - 1}", f"paired {i} {value} {value / 2}"]
            epochs.append(
                {
                    "epoch": i,
                    "default": value,
                    "ten": value / 2,
                    "default_indices": [0, i],
                    "ten_indices": list(range(i, i + 10)),
                }
            )
        save_json(out / "copy-000-paired.json", {"seed": seed, "epochs": epochs})
    _array(out / "copy-004-test_mse_history.npy", values)
    (out / "copy-005-trained_model.pth").write_bytes(b"PRIVATE")
    lines.append("Total time = 2.5")
    (directory / "stdout.log").write_text("\n".join(lines) + "\n", encoding="ascii")
    (directory / "stderr.log").write_bytes(b"PRIVATE")
    run = {
        "status": "success",
        "exit_code": 0,
        "device": "cpu",
        "writable_copy": True,
        "duration_seconds": 3.0,
        "command": command,
        "output_dir": str(out),
        "subdir": ".",
        "pipeline": None,
        "patch_paths": [],
        "repairs": [],
        "rechecks": [],
        "failed_step": None,
        "error_summary": None,
        "stdout_path": str(directory / "stdout.log"),
        "stderr_path": str(directory / "stderr.log"),
        "log_path": str(directory / "run.json"),
    }
    save_json(directory / "run.json", run)
    return run


@pytest.fixture
def trial(tmp_path, monkeypatch):
    directory = tmp_path / "studio" / KEY
    repo = directory / "repositories" / "ndp"
    repo.mkdir(parents=True)
    (repo / "example.py").write_bytes(b"fixture")
    pdf = directory / "paper.pdf"
    pdf.write_bytes(b"fixture")
    case = replace(ndp.CASE, pdf_hash=sha256(pdf))
    monkeypatch.setattr(ndp, "CASE", case)
    archive = case.archive(tmp_path / "evaluation")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(archive, "w") as package:
        package.writestr(f"ndp-{case.commit}/example.py", b"fixture")
    monkeypatch.setattr(ndp_trial, "ARCHIVE_HASH", sha256(archive))

    w = directory / "workspace"
    env = w / "environment"
    env.mkdir(parents=True)
    (env / "Dockerfile").write_text(ndp_trial.dockerfile(), encoding="utf8")
    (env / "build.log").write_text(
        f"#9 exporting manifest list {IMAGE} done\n#9 naming to docker.io/library/{TAG} done\n"
    )
    save_json(
        env / "build_result.json",
        {
            "status": "success",
            "image_tag": TAG,
            "exit_code": 0,
            "log_path": "build.log",
        },
    )
    (w / "planning").mkdir()
    save_json(
        w / "planning/spec.json",
        {
            "image_tag": TAG,
            "experiment_command": list(ndp_trial.COMMAND),
            "device": "cpu",
            "workdir": "/work",
            "experiment_subdir": ".",
            "writable_copy": True,
            "environment": {},
            "pipeline": None,
            "mounts": [
                {"host_path": str(repo), "container_path": "/work", "read_only": True}
            ],
        },
    )
    result = {
        "status": "incomplete",
        "experiment_run": _run(w),
        "stages": [{"stage": "experiment", "status": "completed"}],
    }
    check = {
        "epochs": 1,
        "mse": 0.25,
        "file": "copy-004-test_mse_history.npy",
        "target": case.target,
    }
    save_json(w / "reproduction/result.json", result)
    save_json(w / "reproduction/ndp-check.json", check)
    state = {
        "trial": True,
        "sample": "ndp",
        "id": KEY,
        "status": "finished",
        "folder": "ndp",
        "source": "pdf",
        "repository": case.repo_url,
        "commit": case.commit,
        "ndp_check": check,
        "result": result,
    }
    save_json(directory / "state.json", state)
    return Job(directory, state)


def _save_batch(folder, data):
    save_json(folder / "summary.json", data)
    save_json(
        folder / "manifest.json",
        {k: v for k, v in data.items() if k not in {"completed", "default", "ten"}},
    )


@pytest.fixture
def batch(tmp_path):
    source = tmp_path / "synthetic"
    rows = []
    for seed in ndp_series.SEEDS:
        workspace = source / f"seed-{seed}"
        run = _run(workspace, seed)
        save_json(workspace / "result.json", run)
        rows.append(ndp_series.validate(source, run, seed))
    data = {
        "evidence_version": 1,
        "job": KEY,
        "image": IMAGE,
        "tag": TAG,
        "seeds": list(range(5)),
        "epochs": 30,
        "paper": ndp.CASE.paper_url,
        "commit": ndp.CASE.commit,
        "rows": rows,
        "started": "2026-01-01T10:00:00+00:00",
        "completed": "2026-01-01T10:00:20+00:00",
        "protocol": ndp_report.PROTOCOL,
        "instrumentation_sha256": hashlib.sha256(
            ndp_series.MEASURE.encode()
        ).hexdigest(),
    }
    for key in ("default", "ten"):
        data[key] = ndp_series.summary([r[key] for r in rows])
    _save_batch(source, data)
    return source, data


def _legacy(data):
    del data["evidence_version"]
    for row in data["rows"]:
        del row["evidence_sha256"]


@pytest.mark.parametrize("legacy", [True, False])
def test_export_recheckable_and_private(tmp_path, batch, trial, legacy):
    source, data = batch
    if legacy:
        _legacy(data)
        _save_batch(source, data)
    assert verify_trial(trial)["image"] == IMAGE
    dest = tmp_path / "report"
    report = publish(source, trial, dest)
    assert report == ndp_report.read_json(dest / "report.json")
    assert report["evidence_version"] == (0 if legacy else 1)
    assert report["job"] == KEY
    assert report["trial"]["mse"] == 0.25
    assert report["seconds"] == [3.0] * 5
    assert len(report["records"]) == 5
    assert [len(r) for r in report["records"]] == [30] * 5
    assert report["default"]["mean"] == pytest.approx(3 / 49)
    assert report["ten"]["sem"] == pytest.approx(0.5**0.5 / 98)
    with (dest / "epochs.csv").open(encoding="utf-8-sig", newline="") as stream:
        lines = list(csv.reader(stream))
    assert len(lines) == 151
    assert lines[-1][-2] == "0 30"
    with ZipFile(dest / "evidence.zip") as archive:
        assert archive.testzip() is None
        listing = archive.read("SHA256SUMS.txt").decode().splitlines()
        entries = {name: digest for digest, name in (s.split("  ") for s in listing)}
        assert set(entries) == set(archive.namelist()) - {"SHA256SUMS.txt"}
        for name, digest in entries.items():
            content = archive.read(name)
            assert content == (dest / name).read_bytes()
            assert hashlib.sha256(content).hexdigest() == digest
            assert b"PRIVATE" not in content
            assert str(tmp_path).encode() not in content
            assert b"pytest-" not in content
            assert not name.endswith(".pth")
        assert b"/*REPORT_DATA*/" not in archive.read("index.html")
        assert archive.read("instrumentation.py").decode() == ndp_series.MEASURE
        rows = json.loads(archive.read("summary.json"))["rows"]
        for original, row in zip(data["rows"], rows):
            for key in ("paired", "default_array"):
                assert archive.read(row[key]) == (source / original[key]).read_bytes()
            assert archive.read(row["stdout"]).count(b"paired ") == 30
    with pytest.raises(FileExistsError):
        publish(source, trial, dest)


@pytest.mark.parametrize("damage", ["change", "missing"])
def test_recheck_measurements_after_export(tmp_path, batch, trial, damage):
    from app.studio.evaluation.audit.ndp_metrics import read_batch
    from app.studio.evaluation.audit.verify_ndp_export import verify

    source, _ = batch
    dest = tmp_path / "export"
    report = publish(source, trial, dest)
    verify(dest / "evidence.zip")
    changed = tmp_path / "broken.zip"
    with ZipFile(dest / "evidence.zip") as clean, ZipFile(changed, "w") as copy:
        saved, values = read_batch(clean)
        assert saved == report
        assert values["ten"] == [r[-1]["ten"] for r in report["records"]]
        for name in clean.namelist():
            if name != "epochs.csv":
                copy.writestr(name, clean.read(name))
            elif damage == "change":
                copy.writestr(name, b"changed")
    with ZipFile(changed) as damaged, pytest.raises(ValueError, match="清单"):
        read_batch(damaged)
    with pytest.raises(ValueError):
        verify(changed)


@pytest.mark.parametrize(
    "change",
    [
        "job",
        "image",
        "protocol",
        "commit",
        "incomplete",
        "bool",
        "manifest",
        "digest",
        "duration",
        "path",
        "mean",
        "sem",
        "stdout",
        "array",
        "indices",
        "different_indices",
        "run",
        "extra",
        "instrumentation",
    ],
)
def test_reject_broken_batch(tmp_path, batch, trial, change):
    source, data = batch
    row = data["rows"][0]
    pair = source / row["paired"]
    array = source / row["default_array"]
    raw = pair.parent.parent
    if change == "job":
        data.update(job="e" * 16, tag="paper2run-" + "e" * 16 + ":latest")
    elif change == "image":
        data["image"] = "sha256:" + "b" * 64
    elif change in ("protocol", "commit"):
        data[change] += " changed"
    elif change == "incomplete":
        data["rows"].pop()
    elif change == "bool":
        row["seed"] = False
    elif change == "digest":
        row["evidence_sha256"]["stderr.log"] = "f" * 64
    elif change == "duration":
        row["seconds"] += 5
    elif change == "path":
        row["paired"] = str(pair)
    elif change in ("mean", "sem"):
        data["ten"][change] += 0.01
    elif change == "stdout":
        _legacy(data)
        log = raw / "stdout.log"
        log.write_text(log.read_text().replace("paired 2 ", "paired 3 "))
    elif change == "array":
        _legacy(data)
        _array(array, [0.0] * 30)
    elif change in ("indices", "different_indices", "extra"):
        doc = ndp_report.read_json(pair)
        if change == "indices":
            _legacy(data)
            doc["epochs"][5]["ten_indices"] = [1] * 10
        elif change == "different_indices":
            doc["epochs"][5]["ten_indices"] = list(range(50, 60))
        else:
            _legacy(data)
            doc["epochs"][5]["extra"] = "PRIVATE"
        save_json(pair, doc)
    elif change == "run":
        _legacy(data)
        run = ndp_report.read_json(raw / "run.json")
        run["command"][-1] = "2"
        save_json(raw / "run.json", run)
        save_json(source / "seed-0/result.json", run)
    elif change == "instrumentation":
        data["instrumentation_sha256"] = "a" * 64
    _save_batch(source, data)
    if change == "manifest":
        save_json(source / "manifest.json", {})
    dest = tmp_path / "report"
    with pytest.raises(ValueError):
        publish(source, trial, dest)
    assert not dest.exists()


@pytest.mark.parametrize(
    "change",
    [
        "id",
        "tag",
        "mount",
        "image",
        "result",
        "check",
        "array",
        "repo",
        "status",
        "stale",
    ],
)
def test_reject_unrelated_or_changed_trial(trial, change):
    w = trial.workspace
    if change == "id":
        trial.state["id"] = "e" * 16
    elif change in ("tag", "mount"):
        path = w / "planning/spec.json"
        spec = ndp_report.read_json(path)
        if change == "tag":
            spec["image_tag"] = "other"
        else:
            spec["mounts"][0]["read_only"] = False
        save_json(path, spec)
    elif change == "image":
        (w / "environment/build.log").write_text("build completed")
    elif change == "result":
        save_json(w / "reproduction/result.json", {})
    elif change == "check":
        trial.state["ndp_check"]["mse"] = 0.5
    elif change == "array":
        out = Path(trial.state["result"]["experiment_run"]["output_dir"])
        _array(out / trial.state["ndp_check"]["file"], [0.42])
    elif change == "repo":
        (trial.directory / "repositories/ndp/example.py").write_bytes(b"changed")
    elif change == "status":
        trial.state["status"] = "error"
    elif change == "stale":
        save_json(trial.directory / "state.json", {**trial.state, "status": "stopped"})
    with pytest.raises(ValueError):
        verify_trial(trial)
