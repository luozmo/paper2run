"""Resume team jobs through the loopback API without touching real provisioning."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pymupdf
import pytest
from test_studio_team import REPO, _at, _reply, mock_team  # noqa: F401

from app.models import PaperMetadata, PaperReport
from app.repo_discovery import GitHubRepoDiscovery
from app.studio import server, team
from app.studio.provision import model, windows


@contextmanager
def _serve(root):
    with server.Studio(0, root=root, evaluation=root.parent / "empty") as studio:
        thread = threading.Thread(
            target=studio.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{studio.server_port}",
                trust_env=False,
                headers={"X-Paper2Run": "studio"},
            ) as client:
                yield client, studio.jobs
        finally:
            studio.shutdown()
            thread.join(2)
            for job in list(studio.jobs.jobs.values()):
                if job.snapshot()["status"] in ("waiting", "running"):
                    # Stop the in-process test worker, without changing the captured
                    # on-disk checkpoint. The next Studio will load that exact file.
                    path = job.directory / "state.json"
                    raw = path.read_bytes()
                    job.stop()
                    _at(job, "stopped")
                    path.write_bytes(raw)


class ClientJob:
    def __init__(self, http, jobs, key, trace):
        self.http = http
        self.job = jobs.jobs[key]
        self.url = f"/api/jobs/{key}"
        self.trace = trace

    def state(self, status):
        _at(self.job, status)
        snapshot = self.http.get(self.url).raise_for_status().json()
        self.trace.append(
            [
                snapshot["id"],
                status,
                snapshot.get("checkpoint"),
                (snapshot.get("prompt") or {}).get("actions"),
                snapshot["version"],
            ]
        )
        return snapshot

    def resume(self, state):
        reply = self.http.post(self.url + "/resume", json={"version": state["version"]})
        assert reply.raise_for_status().json()["id"] == state["id"]
        assert (
            self.http.post(
                self.url + "/resume", json={"version": state["version"]}
            ).status_code
            == 409
        )

    def press(self, action, value=""):
        prompt = self.state("waiting")["prompt"]
        assert action in prompt["actions"]
        body = {"prompt": prompt["id"], "action": action, "value": value}
        self.http.post(self.url + "/decide", json=body).raise_for_status()


@pytest.fixture
def fake_resume(request, monkeypatch, tmp_path):
    """Reuse the composition-root fixture and block real model/engine probes."""
    monkeypatch.setattr(
        model, "agent_kwargs", lambda: {"dsh_bin": tmp_path / "fake-dsh"}
    )
    monkeypatch.setattr(windows, "docker_bin", lambda: None)
    data = request.getfixturevalue("mock_team")
    _reply(data.job, "finish")
    _at(data.job, "finished")
    data.extracts = 0
    data.checks = []
    data.ready = {"model": {"ready": True}, "system": {"ready": True}}
    data.inspected = []
    data.image_ready = True
    data.trace = []
    (data.repository / "README.md").write_text(
        "python train.py --epochs 3\n", encoding="utf-8"
    )

    def fake_acquire(self, *, repo_url):
        assert repo_url == REPO
        return shutil.copytree(data.repository, self.repository_root / "studio-test")

    def offline_model(prompt, path, session):
        if path.name == "workspace":
            data.extracts += 1
            return PaperReport(
                paper=PaperMetadata(title="Simulated model")
            ).model_dump_json()
        return data.fake_model(prompt, path, session)

    def setup(_):
        return SimpleNamespace(
            view=lambda **kwargs: data.ready,
            engine=SimpleNamespace(docker_bin=lambda: None),
        )

    agent = team.cli.PaperAnalysisAgent
    monkeypatch.setattr(server, "Setup", setup)
    monkeypatch.setattr(model, "agent_kwargs", dict)
    monkeypatch.setattr(
        team.cli, "PaperAnalysisAgent", lambda **kw: agent(runner=offline_model, **kw)
    )
    monkeypatch.setattr(GitHubRepoDiscovery, "acquire", fake_acquire)
    preflight = team.cli.preflight_base_image

    def record_preflight(**kwargs):
        data.checks.append(kwargs["base_image"])
        return preflight(**kwargs)

    monkeypatch.setattr(team.cli, "preflight_base_image", record_preflight)

    def inspect_image(argv, **kwargs):
        assert argv[1:3] == ["image", "inspect"] and kwargs["check"]
        data.inspected.append(argv[3])
        if not data.image_ready:
            raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(
        team,
        "subprocess",
        SimpleNamespace(
            run=inspect_image,
            DEVNULL=subprocess.DEVNULL,
            SubprocessError=subprocess.SubprocessError,
        ),
    )
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((24, 48), "Simulated local paper\n" + REPO)
        data.pdf = pdf.tobytes()
    return data


def _upload(http, jobs, data):
    key = http.post("/api/jobs/pdf", content=data.pdf).raise_for_status().json()["id"]
    session = ClientJob(http, jobs, key, data.trace)
    session.press("choose", REPO)
    state = session.state("finished")
    assert state["checkpoint"] == "analysis"
    assert not data.extracts and not data.turns
    return session, state


@pytest.mark.parametrize(
    "checkpoint", ["review", "environment", "build", "engine_pending"]
)
def test_resume_same_task_after_restart(fake_resume, tmp_path, checkpoint):
    data = fake_resume
    root = tmp_path / "resume"
    with _serve(root) as (http, jobs):
        session, analysis = _upload(http, jobs, data)
        session.resume(analysis)
        consent = session.state("waiting")
        assert "plan" in consent["prompt"]["actions"]
        assert not data.extracts and not data.turns
        session.press("plan")
        if checkpoint != "review":
            session.press("approve", "B")
        if checkpoint in {"build", "engine_pending"}:
            data.ready["system"]["ready"] = checkpoint == "build"
            session.press("environment")
        before = session.state(
            "finished" if checkpoint == "engine_pending" else "waiting"
        )
        assert before["checkpoint"] == (
            "build" if checkpoint == "engine_pending" else checkpoint
        )
        assert (
            data.extracts == 1
            and not data.checks
            and not data.builds
            and not data.commands
        )
        calls = list(data.turns)
        key = before["id"]

    data.ready["system"]["ready"] = True
    with _serve(root) as (http, jobs):
        session = ClientJob(http, jobs, key, data.trace)
        opened = session.state(
            "finished" if checkpoint == "engine_pending" else "interrupted"
        )
        assert opened["prompt"] is None
        session.resume(opened)
        recovered = session.state("waiting")
        assert recovered["checkpoint"] == before["checkpoint"]
        assert data.extracts == 1 and data.turns == calls
        assert not data.checks and not data.builds and not data.commands
        if before["prompt"]:
            expired = {
                "prompt": before["prompt"]["id"],
                "action": before["prompt"]["actions"][0],
            }
            assert http.post(session.url + "/decide", json=expired).status_code == 409
        if checkpoint == "review":
            session.press("approve", "B")
        if checkpoint in {"review", "environment"}:
            session.press("environment")
        current = session.state("waiting")
        assert current["plan"]["selected_experiment_id"] == "B"
        assert "build" in current["prompt"]["actions"]
        assert len(data.turns) == 2 and not data.checks and not data.builds
        session.press("build")
        current = session.state("waiting")
        assert current["execution"]["data_check"]["filename"] == "B.csv"
        assert len(data.checks) == len(data.builds) == 1
        assert not data.commands
        url = session.url + "/dataset/" + current["prompt"]["id"]
        http.post(url, content=b"value\n2\n").raise_for_status()
        session.press("recheck")
        before = session.state("waiting")
        assert not data.commands
        session.press("run")
        end = session.state("finished")
        assert end["id"] == key and not end.get("checkpoint")
        assert len(jobs.list()) == 1
        assert data.extracts == 1 and len(data.turns) == 2
        assert end["result"]["status"] == (
            "reproduced" if data.metrics else "incomplete"
        )
        assert len(data.commands) == (2 if data.runner else 0)
        assert (
            http.post(
                session.url + "/resume", json={"version": end["version"]}
            ).status_code
            == 409
        )
        assert http.get(session.url + "/files/result").status_code == 404
        assert (session.job.workspace / "reproduction/result.json").is_file()
        (tmp_path / "resume-trace.json").write_text(
            json.dumps(
                {
                    "kind": "simulated model, system checks, repository and Docker",
                    "reloaded_at": checkpoint,
                    "steps": data.trace,
                    "model_extracts": data.extracts,
                    "model_turns": len(data.turns),
                    "builds": len(data.builds),
                    "recorded_commands": data.commands,
                    "status": end["result"]["status"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


def test_resume_declining_consent_and_not_ready_model(fake_resume, tmp_path):
    data = fake_resume
    with _serve(tmp_path / "resume") as (http, jobs):
        session, analysis = _upload(http, jobs, data)
        data.ready["model"]["ready"] = False
        session.resume(analysis)
        pending = session.state("finished")
        assert pending["checkpoint"] == "analysis"
        data.ready["model"]["ready"] = True
        session.resume(pending)
        session.press("finish")
        assert session.state("finished")["checkpoint"] == "analysis"
        assert (
            not data.extracts
            and not data.turns
            and not data.checks
            and not data.commands
        )


@pytest.mark.parametrize(
    "scenario",
    ["saved", "interrupted", "missing_image", "changed_plan", "changed_spec"],
)
def test_execution_checkpoint_does_not_repeat_build(fake_resume, tmp_path, scenario):
    data = fake_resume
    root = tmp_path / "resume"
    with _serve(root) as (http, jobs):
        session, analysis = _upload(http, jobs, data)
        session.resume(analysis)
        session.press("plan")
        session.press("approve", "B")
        session.press("environment")
        session.press("build")
        before = session.state("waiting")
        assert (
            before["checkpoint"] == "execution"
            and "run" not in before["prompt"]["actions"]
        )
        assert len(data.checks) == len(data.builds) == 1 and not data.commands
        assert len(data.inspected) == int(data.runner)
        turns = list(data.turns)
        url = session.url + "/dataset/" + before["prompt"]["id"]
        http.post(url, content=b"value\n2\n").raise_for_status()
        session.press("recheck")
        before = session.state("waiting")
        if scenario != "interrupted":
            session.press("finish")
            assert session.state("finished")["checkpoint"] == "execution"
        key = before["id"]

    with _serve(root) as (http, jobs):
        session = ClientJob(http, jobs, key, data.trace)
        opened = session.state(
            "interrupted" if scenario == "interrupted" else "finished"
        )
        data.inspected.clear()
        if scenario.startswith("changed"):
            path = (
                session.job.workspace
                / "planning"
                / (
                    "spec.json"
                    if scenario == "changed_spec"
                    else "reproduction_plan.json"
                )
            )
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["experiment_name"] = "another experiment"
            path.write_text(json.dumps(doc), encoding="utf-8")
        session.resume(opened)
        if scenario.startswith("changed"):
            assert "不一致" in session.state("error")["error"]
            assert not data.inspected and not data.commands
        else:
            active = session.state("waiting")
            assert active["execution"] == before["execution"]
            assert active["prompt"]["id"] != before["prompt"]["id"]
            assert "run" in active["prompt"]["actions"]
            assert not data.commands and not data.inspected and data.turns == turns
            if data.runner:
                assert "收费" in active["prompt"]["text"]
            assert (
                session.job.workspace / "dataset/B.csv"
            ).read_bytes() == b"value\n2\n"
            data.image_ready = scenario != "missing_image"
            session.press("run")
            if data.runner and not data.image_ready:
                assert "镜像" in session.state("error")["error"]
                assert not data.commands
            else:
                end = session.state("finished")
                assert end["checkpoint"] is None
                assert end["result"]["status"] == (
                    "reproduced" if data.metrics else "incomplete"
                )
                assert len(data.commands) == (2 if data.runner else 0)
            assert len(data.inspected) == int(data.runner)
        assert data.extracts == 1 and data.turns == turns
        assert len(data.checks) == len(data.builds) == 1
        (tmp_path / "execution-trace.json").write_text(
            json.dumps(
                {
                    "kind": "simulation",
                    "scenario": scenario,
                    "steps": data.trace,
                    "model_turns_before": len(turns),
                    "model_turns_after": len(data.turns),
                    "build_count": len(data.builds),
                    "image_checks": data.inspected,
                    "recorded_commands": data.commands,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
