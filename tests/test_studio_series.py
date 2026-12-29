"""Local HTTP and restart checks, no Docker, network services or model calls."""

import threading
import time

import httpx
import pytest

from app.studio.evaluation import series
from app.studio.evaluation import ndp_series, series_evidence
from app.studio.jobs import Conflict, Jobs, now, save_json
from app.studio.server import Studio

KEY = "a" * 16
BASE = f"/api/jobs/{KEY}/series"


@pytest.fixture
def ready(tmp_path, monkeypatch):
    folder = tmp_path / "jobs" / KEY
    folder.mkdir(parents=True)
    state = {
        "schema": 1,
        "id": KEY,
        "source": "pdf",
        "sample": "ndp",
        "title": "NDP",
        "status": "finished",
        "trial": True,
        "version": 2,
        "ndp_check": {"epochs": 1, "mse": 0.2},
        "stage": "报告",
        "created": now(),
        "updated": now(),
    }
    save_json(folder / "state.json", state)
    monkeypatch.setattr(ndp_series.cli, "DockerSandboxRunner", object, raising=False)
    monkeypatch.setattr(series_evidence, "verify_trial", lambda job: {"image": "fixed"})

    def fake_publish(source, job, dest):
        data = {
            "completed": now(),
            "job": job.directory.name,
            "seconds": [3] * 5,
            "ten": {"mean": 0.02},
            "default": {"mean": 0.03},
        }
        dest.mkdir()
        save_json(dest / "report.json", data)
        for name in ("index.html", "epochs.csv", "evidence.zip"):
            (dest / name).write_text("test", encoding="utf-8")
        return data

    monkeypatch.setattr(series_evidence, "publish", fake_publish)
    return folder


def wait_idle(jobs):
    until = time.monotonic() + 5
    while jobs.series_owner and time.monotonic() < until:
        time.sleep(0.01)
    assert not jobs.series_owner


def test_no_paper_specific_route(ready):
    with Studio(0, root=ready.parent) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False) as client:
                assert "series" not in client.get("/api/home").json()["jobs"][0]
                assert client.get(BASE + "/" + "f"*16).status_code == 404
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("status", sorted(series.BUSY))
def test_restart_does_not_auto_run(ready, status):
    batch = ready / "series" / ("f" * 16)
    batch.mkdir(parents=True)
    save_json(
        batch / "record.json",
        {
            "job": KEY,
            "id": batch.name,
            "status": status,
            "origin": "studio",
            "created": now(),
            "updated": now(),
            "version": 3,
            "completed": 2,
        },
    )
    jobs = Jobs(ready.parent)
    mgr = series.Series(jobs)
    row = mgr.list(jobs.jobs[KEY])[0]
    assert (
        row["status"] == "interrupted" and row["completed"] == 2 and row["version"] == 4
    )
    assert jobs.series_owner is None


def test_attach_once(ready):
    source = ready.parent / "verified"
    source.mkdir()
    save_json(source / "summary.json", {"job": KEY})
    key = series.attach(ready, source)
    assert series.attach(ready, source) == key
    jobs = Jobs(ready.parent)
    mgr = series.Series(jobs)
    record = mgr.list(jobs.jobs[KEY])
    assert len(record) == 1 and record[0]["origin"] == "import"
    assert "digests" not in record[0]
    assert mgr.detail(jobs.jobs[KEY], key)["report"]["job"] == KEY
    with pytest.raises(Conflict):
        mgr.prepare(jobs.jobs[KEY], key)


def test_error_retry_and_expiry(ready, monkeypatch):
    jobs = Jobs(ready.parent)
    mgr = series.Series(jobs)
    job = jobs.jobs[KEY]

    def failed(*args, **kwargs):
        raise RuntimeError("token=private")

    monkeypatch.setattr(ndp_series, "execute", failed)
    old = mgr.prepare(job, "")["ticket"]
    monkeypatch.setattr(series.time, "monotonic", lambda: 10**12)
    with pytest.raises(Conflict):
        mgr.start(job, "", old)
    row = mgr.start(job, "", mgr.prepare(job, "")["ticket"])
    wait_idle(jobs)
    failed = mgr.detail(job, row["id"])["batch"]
    assert failed["status"] == "error" and "private" not in failed["message"]
    assert "ticket" in mgr.prepare(job, row["id"])


@pytest.mark.parametrize(
    "external, endpoint, ok",
    [
        (True, b"npipe:////./pipe/docker_engine", False),
        (False, b"tcp://host:2375", False),
        (False, b"unix:///var/run/docker.sock", True),
    ],
)
def test_check_local_never_contacts_unconfirmed_engine(
    tmp_path, monkeypatch, external, endpoint, ok
):
    from types import SimpleNamespace

    from app.studio.provision import windows

    cli = tmp_path / "docker"
    item = windows.Inventory(windows=False, cli=cli, external=external)
    monkeypatch.setattr(windows, "inventory", lambda: item)
    monkeypatch.setattr(windows, "_last", None)
    commands = []

    def run(command, **opts):
        commands.append(command[1])
        return SimpleNamespace(
            returncode=0, stdout=endpoint if command[1] == "context" else b"linux"
        )

    monkeypatch.setattr(windows.actions.subprocess, "run", run)
    assert windows.check_local(lambda _: None) is ok
    assert commands == (
        [] if external else ["context", "version"] if ok else ["context"]
    )
