"""Cross-version transfer tests. The only records used are created in tmp_path."""

import hashlib
import json
import time

import pytest
from test_studio_resume import ClientJob, _serve, _upload, fake_resume  # noqa: F401
from test_studio_team import mock_team  # noqa: F401

from app.studio import restore
from app.studio.jobs import save_json


def fingerprints(folder):
    return {
        file.relative_to(folder).as_posix(): hashlib.sha256(
            file.read_bytes()
        ).hexdigest()
        for file in folder.rglob("*")
        if file.is_file()
    }


def seed(data, source):
    with _serve(source / "artifacts" / "studio") as (http, jobs):
        session, first = _upload(http, jobs, data)
        session.resume(first)
        session.press("plan")
        session.press("approve", "B")
        session.press("environment")
        session.press("finish")
        state = session.state("finished")
        task = session.job.directory
        raw = session.job.snapshot()
        raw.pop("checkout", None)
        raw.update(status="error", error="Environment repair agent exceeded max steps")
        raw["events"] += [
            {
                "at": raw["updated"],
                "stage": "环境检查",
                "text": "跳过重复读取 repo/fixture.py",
            }
        ] * 6
        save_json(task / "state.json", raw)
        env = task / "workspace" / "environment"
        save_json(env / "preflight.json", {"status": "pulled"})
        (env / "docker-config").mkdir()
        (env / "docker-config" / "config.json").write_text(
            "ignored fixture", encoding="utf-8"
        )
        return task, state["id"]


def test_restore_only_chosen_task_and_leave_origin_intact(
    tmp_path, request, monkeypatch
):
    data = request.getfixturevalue("fake_resume")
    source = tmp_path / "earlier"
    original, key = seed(data, source)
    original_digest = fingerprints(source)
    calls = len(data.turns)
    monkeypatch.setattr(restore, "choose_folder", lambda: source)
    newer = tmp_path / "current"
    with _serve(newer) as (http, jobs):
        assert (
            http.post("/api/restore/choose", json={"path": "arbitrary"}).status_code
            == 400
        )
        first = http.post("/api/restore/choose", json={}).raise_for_status().json()
        assert len(first["rows"]) == 1 and str(tmp_path) not in json.dumps(first)
        assert not first["rows"][0]["exists"] and not jobs.jobs
        token = {"ticket": first["rows"][0]["ticket"]}
        reply = http.post("/api/restore/apply", json=token).raise_for_status().json()
        assert reply == {"id": key, "copied": True}
        assert http.post("/api/restore/apply", json=token).status_code == 409
        assert not (
            newer / key / "workspace" / "environment" / "docker-config"
        ).exists()
        assert (newer / key / "paper.pdf").read_bytes() == (
            original / "paper.pdf"
        ).read_bytes()
        assert len(data.turns) == calls
    data.ready["model"]["ready"] = False
    with _serve(newer) as (http, jobs):
        session = ClientJob(http, jobs, key, data.trace)
        state = session.state("error")
        assert (
            state["recovery"]["code"] == "legacy_loop"
            and state["recovery"]["base"] == "pulled"
        )
        assert state["restored"] is True
        assert state["plan"]["selected_experiment_id"] == "B"
        session.resume(state)
        assert session.state("waiting")["checkpoint"] == "build"
        assert not data.builds and not data.checks
        session.press("build")
        assert "recheck" in session.state("waiting")["prompt"]["actions"]
        session.press("finish")
        current = session.state("finished")
        assert len(data.turns) == calls
        assert len(data.builds) == len(data.checks) == 1
        assert not data.commands
        rows = http.post("/api/restore/choose", json={}).json()["rows"]
        assert rows[0]["exists"] is True
        assert http.post(
            "/api/restore/apply", json={"ticket": rows[0]["ticket"]}
        ).json() == {"id": key, "copied": False}
        assert session.state("finished")["version"] == current["version"]
    assert original_digest == fingerprints(source)


@pytest.mark.parametrize("case", ["changed", "expired", "invalid", "cancel"])
def test_restore_invalidated_selection(tmp_path, request, monkeypatch, case):
    data = request.getfixturevalue("fake_resume")
    source = tmp_path / "old"
    directory, key = seed(data, source)
    monkeypatch.setattr(
        restore, "choose_folder", lambda: None if case == "cancel" else source
    )
    now = time.monotonic()
    from types import SimpleNamespace

    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(restore, "time", clock)
    with _serve(tmp_path / "fresh") as (http, jobs):
        response = http.post("/api/restore/choose", json={}).json()
        if case == "cancel":
            assert not response["rows"] and response["cancelled"] and not jobs.jobs
            return
        if case == "expired":
            now += 301
        if case == "changed":
            data = json.loads((directory / "state.json").read_bytes())
            save_json(directory / "state.json", dict(data, version=data["version"] + 1))
        if case == "invalid":
            (directory / "workspace" / "result.json").rename(
                directory / "workspace" / "absent.json"
            )
        body = {"ticket": response["rows"][0]["ticket"]}
        assert http.post("/api/restore/apply", json=body).status_code == (
            400 if case == "invalid" else 409
        )
        assert not jobs.jobs and not (tmp_path / "fresh" / key).exists()


@pytest.mark.parametrize("issue", ["receipt", "source_file", "no_environment"])
def test_restore_checks_copy_and_missing_files(request, tmp_path, monkeypatch, issue):
    from app.studio.jobs import Job
    from app.studio.repository import verify

    data = request.getfixturevalue("fake_resume")
    source = tmp_path / "old"
    directory, key = seed(data, source)
    state = json.loads((directory / "state.json").read_bytes())
    repo, checkout = verify(Job(directory, state))
    if issue == "receipt":
        save_json(
            directory / "state.json",
            dict(state, checkout=checkout, folder="stale-name"),
        )
    if issue == "no_environment":
        file = directory / "workspace" / "environment" / "environment_plan.json"
        file.rename(file.with_suffix(".unavailable"))
    if issue == "source_file":
        copy = restore.shutil.copyfile

        def changed(src, dest):
            result = copy(src, dest)
            if src.name == "README.md":
                src.write_text("changed after selection", encoding="utf-8")
            return result

        monkeypatch.setattr(restore.shutil, "copyfile", changed)
    monkeypatch.setattr(restore, "choose_folder", lambda: source)
    with _serve(tmp_path / "new") as (http, jobs):
        ticket = http.post("/api/restore/choose", json={}).json()["rows"][0]["ticket"]
        reply = http.post("/api/restore/apply", json={"ticket": ticket})
        if issue == "source_file":
            assert reply.status_code == 409 and key not in jobs.jobs
            assert not (jobs.root / key).exists()
            return
        assert reply.json() == {"id": key, "copied": True}
        client = ClientJob(http, jobs, key, data.trace)
        old = client.state("error")
        assert client.job.snapshot()["folder"] == repo.name
        client.resume(old)
        if issue == "no_environment":
            stopped = client.state("error")
            assert stopped["recovery"]["code"] == "environment"
            assert "环境方案" in stopped["error"] and stopped["checkpoint"] == "build"
        else:
            assert "build" in client.state("waiting")["prompt"]["actions"]
        assert not data.checks and not data.builds
