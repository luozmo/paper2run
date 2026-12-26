"""Exercise series execution offline, including the integrated runner's file layout."""

import json
import struct
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.studio.evaluation import ndp_report
from app.studio.evaluation import ndp_series as series

IMAGE = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def write(path, value):
    path.write_text(json.dumps(value), encoding="utf8")


def fake_run(workspace, seed, *, fail=False, live=None):
    directory = workspace / "reproduction" / "runs" / ("paper2run-" + uuid4().hex)
    out = directory / "outputs"
    out.mkdir(parents=True)
    raw = {
        "command": ["python", "-c", series.MEASURE, str(seed)],
        "writable_copy": True,
        "device": "cpu",
        "duration_seconds": 1.5,
        "output_dir": str(out),
        "stdout_path": str(directory / "stdout.log"),
        "stderr_path": str(directory / "stderr.log"),
        "log_path": str(directory / "run.json"),
        "status": "failed" if fail else "success",
        "exit_code": 1 if fail else 0,
    }
    write(directory / "run.json", raw)
    (directory / "stderr.log").write_bytes(b"")
    epochs = [
        {
            "epoch": i,
            "default": seed + i / 100,
            "ten": seed + i / 200,
            "default_indices": [0, 5],
            "ten_indices": list(range(10)),
        }
        for i in range(1, 31)
    ]
    with (directory / "stdout.log").open("w", encoding="utf8") as log:
        print("cpu\nLoading Data\nParameters = [28932]\nTraining", file=log)
        for item in epochs:
            print("Epoch", item["epoch"] - 1, file=log)
            print("paired", item["epoch"], item["default"], item["ten"], file=log)
            if live is not None and item["epoch"] == 1:
                log.flush()
                assert live.wait(5), "No progress until runner returned"
        print("Total time = 1.2", file=log)
    write(out / "copy-000-paired.json", {"seed": seed, "epochs": epochs})
    header = b"{'descr': '<f8', 'fortran_order': False, 'shape': (30,), }\n"
    (out / "copy-004-test_mse_history.npy").write_bytes(
        b"\x93NUMPY\x01\x00"
        + struct.pack("<H", len(header))
        + header
        + struct.pack("<30d", *(row["default"] for row in epochs))
    )
    return SimpleNamespace(**raw, model_dump=lambda *, mode: raw)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    job = tmp_path / "studio" / ("f" * 16)
    repo = job / "repositories" / "ndp"
    repo.mkdir(parents=True)
    output = tmp_path / "series"
    tag = series.cli._build_image_tag(job.name)
    write(job / "state.json", {"id": job.name, "folder": "ndp", "trial": True})
    state = SimpleNamespace(
        calls=[],
        events=[],
        fail=None,
        live=None,
        image=IMAGE,
        external=False,
        paths=(job, output),
        manifest=output / "manifest.json",
        inspect=0,
    )

    class Runner:
        def __init__(self, *, workspace, repository_path, docker_bin, allow_gpu):
            assert repository_path == repo and not allow_gpu
            self.workspace = workspace

        def run(self, *, request):
            seed = int(request.command[-1])
            assert request.command == ["python", "-c", series.MEASURE, str(seed)]
            assert request.image_tag == IMAGE and not request.network_enabled
            assert request.environment == {"PYTHONHASHSEED": str(seed)}
            assert request.writable_copy and request.timeout_seconds == 1800
            assert request.mounts == [
                {"host_path": str(repo), "container_path": "/work", "read_only": True}
            ]
            state.calls.append(seed)
            return fake_run(
                self.workspace, seed, fail=state.fail == seed, live=state.live
            )

    def inspect(args, *, text, timeout, stderr, creationflags):
        state.inspect += 1
        assert args == ["engine", "image", "inspect", tag, "--format", "{{.Id}}"]
        return state.image + "\n"

    monkeypatch.setattr(series, "_inputs", lambda path: (repo, tag, IMAGE))
    monkeypatch.setattr(series, "docker_bin", lambda: "engine")
    monkeypatch.setattr(series.detect, "_context", lambda _: (state.external, ()))
    monkeypatch.setattr(series.actions, "local_endpoint", lambda _: True)
    monkeypatch.setattr(series.subprocess, "check_output", inspect)
    monkeypatch.setattr(series.cli, "DockerSandboxRunner", Runner, raising=False)
    monkeypatch.setattr(series, "RunRequest", SimpleNamespace)
    timestamps = iter(["2026-12-26T00:00:00+00:00"])
    monkeypatch.setattr(
        series, "now", lambda: next(timestamps, "2026-12-26T00:00:10+00:00")
    )
    return state


def test_live_events_pause_and_resume(batch):
    batch.live = Event()

    def record(event):
        batch.events.append(event)
        if event["epoch"] == 1:
            batch.live.set()

    assert (
        series.execute(*batch.paths, progress=record, should_pause=batch.live.is_set)
        == "paused"
    )
    assert batch.calls == [0]
    assert [
        e["epoch"] for e in batch.events if "ten" in e and "seconds" not in e
    ] == list(range(1, 31))
    assert batch.events[-2]["completed"] == 1
    assert batch.events[-2]["seconds"] == 1.5
    assert batch.events[-1]["epoch"] == 0 and batch.events[-1]["seed"] == 1
    first = read(batch.manifest)["rows"][0]
    assert len(first["evidence_sha256"]) == 6
    summary = batch.paths[1] / "summary.json"
    assert not summary.exists()
    assert series.execute(*batch.paths, resume=True, progress=record) == "completed"
    assert batch.calls == list(range(5))
    assert read(summary)["rows"][0] == first
    assert read(summary)["ten"]["mean"] == pytest.approx(2.15)
    verified, records = ndp_report.load_series(batch.paths[1])
    assert verified == read(summary)
    assert len(records) == 5 and all(len(row) == 30 for row in records)
    assert batch.events[-1]["completed"] == 5
    with pytest.raises(FileExistsError):
        series.execute(*batch.paths, resume=True)
    with pytest.raises(FileExistsError):
        series.execute(*batch.paths)


def test_noncontiguous_legacy_checkpoint_and_interrupted_manifest_swap(batch):
    assert series.execute(*batch.paths, should_pause=lambda: True) == "paused"
    metadata = read(batch.manifest)
    metadata.pop("evidence_version")
    for seed in (4, 1):
        root = batch.paths[1]
        workspace = root / f"seed-{seed}"
        run = fake_run(workspace, seed).model_dump(mode="json")
        write(workspace / "result.json", run)
        if seed == 4:
            row = series.validate(root, run, seed)
            row.pop("evidence_sha256")
            metadata["rows"].append(row)
    write(batch.manifest, metadata)
    assert (
        series.execute(*batch.paths, resume=True, progress=batch.events.append)
        == "completed"
    )
    assert [e["seed"] for e in batch.events[:2]] == [1, 4]
    assert all(e["completed"] == 2 and "seconds" in e for e in batch.events[:2])
    assert batch.calls == [0, 2, 3]
    rows = read(batch.manifest)["rows"]
    assert [row["seed"] for row in rows] == list(range(5))
    assert all("evidence_sha256" in row for row in rows)


def test_retry_preserves_failure_and_only_reads_current_log(batch):
    batch.fail = 1
    with pytest.raises(RuntimeError, match="种子 1"):
        series.execute(*batch.paths)
    (failure,) = (batch.paths[1] / "seed-1").glob("failed-*.json")
    log = Path(read(failure)["stdout_path"])
    before = failure.read_bytes(), log.read_bytes()
    batch.fail = None
    assert (
        series.execute(*batch.paths, progress=batch.events.append, resume=True)
        == "completed"
    )
    assert batch.calls == [0, 1, 1, 2, 3, 4]
    assert [e["epoch"] for e in batch.events if e["seed"] == 1] == [*range(31), 30]
    assert before == (failure.read_bytes(), log.read_bytes())


@pytest.mark.parametrize(
    "change",
    [
        "image",
        "job",
        "seeds",
        "epochs",
        "protocol",
        "instrumentation_sha256",
        "duplicate",
        "paired",
        "default_array",
        "ten",
        "indices",
        "stdout",
        "stderr",
        "npy",
        "id",
        "command",
        "device",
        "output_dir",
        "log_path",
        "run_log",
        "digest",
    ],
)
def test_reject_changed_evidence_before_resuming(batch, change):
    assert (
        series.execute(*batch.paths, should_pause=lambda: bool(batch.calls)) == "paused"
    )
    output = batch.paths[1]
    meta = read(batch.manifest)
    row = meta["rows"][0]
    path = output / "seed-0" / "result.json"
    run = read(path)
    if change in meta:
        meta[change] = "changed"
    elif change == "duplicate":
        meta["rows"].append(row)
    elif change in ("paired", "default_array"):
        row[change] = "../other"
    elif change in ("ten", "indices", "id"):
        paired = output / row["paired"]
        data = read(paired)
        if change == "ten":
            data["epochs"][3]["ten"] = 9
        elif change == "indices":
            data["epochs"][3]["default_indices"] = [0, 7]
        else:
            data["seed"] = False
        write(paired, data)
    elif change == "npy":
        (output / row["default_array"]).write_bytes(b"changed")
    elif change in ("stdout", "stderr"):
        Path(run[f"{change}_path"]).write_bytes(b"changed")
    elif change == "run_log":
        write(Path(run["log_path"]), dict(run, device="cuda"))
    elif change == "digest":
        del row["evidence_sha256"]
    else:
        write(path, dict(run, **{change: "changed"}))
    write(batch.manifest, meta)
    before = batch.manifest.read_bytes()
    with pytest.raises(ValueError):
        series.execute(*batch.paths, resume=True)
    assert batch.calls == [0]
    assert before == batch.manifest.read_bytes()


def test_misleading_local_context(batch, monkeypatch):
    monkeypatch.setattr(series.actions, "local_endpoint", lambda _: False)
    with pytest.raises(ValueError, match="本机 Docker"):
        series.execute(*batch.paths)
    assert batch.inspect == 0


@pytest.mark.parametrize(
    "engine,reason", [("ready", "原试跑镜像"), ("unavailable", "检查连接")]
)
def test_missing_image_or_service(batch, monkeypatch, engine, reason):
    def missing(*args, **kwargs):
        raise OSError()

    monkeypatch.setattr(series.subprocess, "check_output", missing)
    monkeypatch.setattr(series.actions, "check", lambda *_: engine)
    with pytest.raises(ValueError, match=reason):
        series.execute(*batch.paths)
    assert not batch.calls


def test_image_gate_and_external_context(batch):
    batch.external = True
    with pytest.raises(ValueError, match="本机"):
        series.execute(*batch.paths)
    assert batch.inspect == 0
    batch.external = False
    with pytest.raises(ValueError, match="镜像"):
        series.execute(*batch.paths, expected_image=OTHER)
    batch.image = "invalid"
    with pytest.raises(ValueError, match="镜像"):
        series.execute(*batch.paths)
    assert not batch.paths[1].exists()
    batch.image = IMAGE

    def change(event):
        if event["completed"] == 1:
            batch.image = OTHER

    with pytest.raises(ValueError, match="镜像"):
        series.execute(*batch.paths, progress=change)
    with pytest.raises(ValueError, match="镜像"):
        series.execute(*batch.paths, resume=True)
    assert batch.calls == [0]


def test_lock_rejects_competing_execution(batch):
    with (
        series._exclusive(batch.paths[0].name),
        pytest.raises(RuntimeError, match="运行中"),
    ):
        series.execute(*batch.paths)
    assert batch.calls == []
    assert series.execute(*batch.paths, should_pause=lambda: True) == "paused"


def test_zero_exit_with_broken_output_is_retryable(batch, monkeypatch):
    validate = series.validate

    def damaged(root, raw, seed):
        (Path(raw["output_dir"]) / "copy-000-paired.json").write_bytes(b"{}")
        return validate(root, raw, seed)

    monkeypatch.setattr(series, "validate", damaged)
    with pytest.raises(ValueError, match="未通过复核"):
        series.execute(*batch.paths)
    assert read(batch.manifest)["rows"] == []
    (failure,) = (batch.paths[1] / "seed-0").glob("failed-*.json")
    damaged_file = Path(read(failure)["output_dir"]) / "copy-000-paired.json"
    monkeypatch.setattr(series, "validate", validate)
    assert series.execute(*batch.paths, resume=True) == "completed"
    assert batch.calls == [0, 0, 1, 2, 3, 4]
    assert failure.exists() and damaged_file.read_bytes() == b"{}"


def test_legacy_failed_result_kept_after_retry(batch):
    assert series.execute(*batch.paths, should_pause=lambda: True) == "paused"
    directory = batch.paths[1] / "seed-0"
    failed = fake_run(directory, 0, fail=True).model_dump(mode="json")
    write(directory / "result.json", failed)
    assert series.execute(*batch.paths, resume=True) == "completed"
    (retained,) = directory.glob("failed-*.json")
    assert read(retained) == failed
    assert read(directory / "result.json")["status"] == "success"
