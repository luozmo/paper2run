"""Local HTTP and restart checks, no Docker, network services or model calls."""

import threading
import time

import httpx
import pytest

from app.studio import series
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


def test_pause_resume_http(monkeypatch, ready):
    original = (ready / "state.json").read_bytes()
    entered = threading.Event()
    release = threading.Event()

    def fake_execute(directory, raw, *, progress, should_pause, resume, expected_image):
        assert directory == ready
        assert expected_image == "fixed"
        if not resume:
            raw.mkdir()
            progress({"completed": 0, "seed": 0, "epoch": 4, "message": "training"})
            entered.set()
            assert release.wait(5)
            assert should_pause()
            progress(
                {
                    "completed": 1,
                    "seed": 0,
                    "epoch": 30,
                    "message": "saved",
                    "default": 0.1,
                    "ten": 0.2,
                    "seconds": 9,
                }
            )
            return "paused"
        assert raw.exists() and not should_pause()
        save_json(raw / "summary.json", {})
        return "completed"

    monkeypatch.setattr(ndp_series, "execute", fake_execute)
    with Studio(0, root=ready.parent, evaluation=ready.parent / "eval") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}",
                trust_env=False,
                headers={"X-Paper2Run": "studio"},
            ) as client:

                def post(route, **payload):
                    return client.post(f"{BASE}/{route}", json=payload)

                assert post("prepare", batch="../").status_code == 400
                assert post("start", ticket="no").status_code == 409
                assert (
                    client.post(
                        BASE + "/prepare",
                        json={},
                        headers={"Origin": "https://example.invalid"},
                    ).status_code
                    == 403
                )
                ticket = post("prepare").json()["ticket"]
                assert not (ready / "series").exists()
                key = post("start", ticket=ticket).json()["id"]
                assert entered.wait(3)
                assert post("start", ticket=ticket).status_code == 409
                assert post("prepare").status_code == 409
                with pytest.raises(Conflict):
                    server.jobs.start("pdf", "paper", lambda job: None)
                url = f"{BASE}/{key}"
                assert client.get(url).json()["batch"]["epoch"] == 4
                assert client.get(url + "/csv").status_code == 409
                assert client.get(url + "/raw").status_code == 404
                assert post("pause", batch=key).json()["status"] == "pausing"
                assert post("pause", batch=key).status_code == 409
                release.set()
                wait_idle(server.jobs)
                paused = client.get(url).json()["batch"]
                assert (
                    paused["status"] == "paused"
                    and paused["results"][0]["seconds"] == 9
                )
                assert (
                    client.get("/api/home").json()["jobs"][0]["series"]["status"]
                    == "paused"
                )
                assert post("start", batch=key, ticket=ticket).status_code == 409
                next_ticket = post("prepare", batch=key).json()["ticket"]
                assert post("start", ticket=next_ticket).status_code == 409
                assert post("start", batch=key, ticket=next_ticket).json()["id"] == key
                wait_idle(server.jobs)
                detail = client.get(url).json()
                assert detail["batch"]["status"] == "completed"
                assert detail["report"]["job"] == KEY
                assert post("prepare", batch=key).status_code == 409
                for kind in series.FILES:
                    response = client.get(url + "/" + kind)
                    if kind in ("json", "evidence"):
                        assert response.status_code == 404
                        continue
                    assert (
                        response.status_code == 200
                        and "attachment" in response.headers["Content-Disposition"]
                    )
                assert (ready / "state.json").read_bytes() == original
                next((ready / "series").glob("*/*/epochs.csv")).write_text(
                    "changed", encoding="utf-8"
                )
                assert client.get(url + "/csv").status_code == 409
        finally:
            release.set()
            server.shutdown()
            thread.join(2)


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
