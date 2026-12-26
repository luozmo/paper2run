"""Only generated repositories, fixture HTTP jobs and scripted repair decisions."""

import json
import os
import shutil
import subprocess

import pytest
from test_studio_resume import ClientJob, _serve, _upload, fake_resume  # noqa: F401
from test_studio_team import REPO, _at, _build, _reply, mock_team  # noqa: F401

from app.studio import recovery, repository
from app.studio.jobs import Job, save_json
from app.studio.repair import CALL_LIMIT, Evidence


def sample_files(data):
    job = data.job
    _at(job, "waiting")
    folder = job.directory / "repositories" / "studio-fixture"
    for name in "ABCDE":
        (folder / f"{name}.txt").write_text(f"observation-{name}", encoding="utf8")
    return folder


def request_files(sequence):
    return [{"action": "read_file", "path": f"repo/{name}.txt"} for name in sequence]


def test_checked_first_build_is_local_and_requires_no_agent(request):
    data = request.getfixturevalue("mock_team")
    _build(data)
    state = _at(data.job, "waiting")
    assert "recheck" in state["prompt"]["actions"]
    assert state["build_progress"]["calls"] == 0
    assert len(data.turns) == 2 and len(data.builds) == 1 and not data.commands


def test_repo_facts_then_abc_cycle_then_real_next_action(request):
    data = request.getfixturevalue("mock_team")
    sample_files(data)
    data.failed_builds = 1
    data.actions = [
        {
            "action": "ask_human",
            "question": "请确认仓库是否属于授权范围并提供 Git 版本。",
        },
        *request_files("ABCDEABC"),
        {
            "action": "write_file",
            "path": "Dockerfile",
            "content": "FROM python:3.12\nWORKDIR /workspace\n",
        },
        {"action": "docker_build"},
    ]
    _build(data)
    assert len(data.turns) == 2
    _reply(data.job, "repair")
    changed = _at(data.job, "waiting")
    assert changed["prompt"]["actions"] == ["build", "finish"]
    assert len(data.builds) == 1
    prompt = data.turns[-1][1]
    assert "任务获准" in prompt and "论文发表" in prompt
    assert all("observation-" + letter in prompt for letter in "ABCDE")
    assert "已复用" in prompt
    _reply(data.job, "build")
    completed = _at(data.job, "waiting")
    info = completed["build_progress"]
    assert (info["reads"], info["reused"], info["facts"]) == (5, 3, 1)
    assert info["calls"] == 10 and info["builds"] == 2
    assert len(data.builds) == 2 and len(data.turns) == 12
    assert not data.commands and "recheck" in completed["prompt"]["actions"]


def test_stuck_across_files_never_rebuilds_same_recipe(request):
    data = request.getfixturevalue("mock_team")
    sample_files(data)
    data.failed_builds = 1
    data.actions = request_files("ABCDEABCABCABCABC")
    _build(data)
    _reply(data.job, "repair")
    state = _at(data.job, "error")
    assert state["blocker"] == "cycle"
    assert state["build_progress"]["reads"] == 5
    assert state["build_progress"]["reused"] == 4
    assert state["build_progress"]["calls"] == 9 < CALL_LIMIT
    assert len(data.builds) == 1 and len(data.turns) == 11 and not data.commands
    assert "重复" in state["error"]
    assert "exceeded" not in state["error"]
    assert (data.job.workspace / "environment" / "build.log").exists()


def test_files_change_and_scope(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    file = repo / "A"
    file.write_text("first", encoding="utf8")
    memory = Evidence(repo, tmp_path)
    assert memory.read("repo/A")[1]
    assert not memory.read(r"repo\A")[1]
    assert memory.summary()["repo/A"]["content"] == "first"
    old = memory.summary()["repo/A"]["sha256"]
    file.write_text("second-version", encoding="utf8")
    assert memory.read("repo/A")[1]
    assert old != memory.summary()["repo/A"]["sha256"]
    for invalid in (
        "repo/../A",
        "repo/.git/config",
        "repo/.env",
        "/A",
        "C:/data",
        "repo/./A",
        "docker-config/config.json",
    ):
        assert not memory.read(invalid)[1]
    assert memory.reads == 2 and memory.reused == 1
    assert "未找到" in memory.read("repo/missing.txt")[0]


@pytest.mark.skipif(not shutil.which("git"), reason="requires a local Git CLI")
def test_real_local_git_head_and_receipt(tmp_path):
    folder = tmp_path / "repositories" / "source"
    folder.mkdir(parents=True)
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}

    def git(*args):
        result = subprocess.run(
            [
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "-C",
                str(folder),
                *args,
            ],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        return result.stdout.strip()

    git("init")
    git("remote", "add", "origin", REPO)
    git("commit", "--allow-empty", "-m", "fixture")
    job = Job(tmp_path, {"repository": REPO, "folder": "source"})
    repo, receipt = repository.verify(job)
    assert repo == folder and receipt["revision"] == git("rev-parse", "HEAD")
    assert receipt["kind"] == "git"
    job.state["checkout"] = receipt
    job.state["folder"] = "../changed"
    assert repository.verify(job)[0] == repo
    git("commit", "--allow-empty", "-m", "other")
    with pytest.raises(repository.RepositoryProblem, match="版本"):
        repository.verify(job)
    git("remote", "set-url", "origin", "https://github.com/example/different")
    with pytest.raises(repository.RepositoryProblem, match="来源"):
        repository.verify(job)


@pytest.mark.parametrize(
    "folder", ["..", "bad/other", "../other", "missing", r"repo\sub", "C:/etc"]
)
def test_reject_unverified_checkout(tmp_path, folder):
    with pytest.raises(repository.RepositoryProblem):
        repository.verify(Job(tmp_path, {"folder": folder, "repository": REPO}))


def test_reload_old_failed_task_retains_analysis_and_downloaded_base(request, tmp_path):
    data = request.getfixturevalue("fake_resume")
    root = tmp_path / "resume"
    with _serve(root) as (http, jobs):
        client, first = _upload(http, jobs, data)
        client.resume(first)
        client.press("plan")
        client.press("approve", "B")
        client.press("environment")
        client.press("finish")
        state = client.state("finished")
        key = state["id"]
        folder = client.job.workspace / "environment"
        old_log = folder / "agent_events.jsonl"
        old_log.write_text("synthetic-only-test", encoding="utf8")
        before_plan = (
            client.job.workspace / "planning" / "reproduction_plan.json"
        ).read_bytes()
        state = client.job.snapshot()
        state.pop("checkout", None)
        state.update(
            status="error",
            error="环境构建未完成。Environment repair agent exceeded max steps",
        )
        state["events"] += [{"stage": "环境预检", "text": "基础镜像下载成功"}]
        state["events"] += [
            {"stage": "环境 Agent", "text": f"跳过重复读取 {name} test-private-value"}
            for name in "ABCABC"
        ]
        save_json(client.job.directory / "state.json", state)
        baseline = len(data.turns)
    data.ready["model"]["ready"] = False
    with _serve(root) as (http, jobs):
        client = ClientJob(http, jobs, key, data.trace)
        legacy = client.state("error")
        assert legacy["recovery"]["code"] == "legacy_loop"
        diagnosis = http.get(client.url + "/files/diagnostics").raise_for_status()
        assert diagnosis.json()["counts"] == {"skipped": 6}
        assert diagnosis.json()["base"] == "pulled"
        assert (
            b"test-private-value" not in diagnosis.content
            and REPO not in diagnosis.text
        )
        assert str(tmp_path) not in diagnosis.text
        assert not data.checks and not data.builds
        client.resume(legacy)
        review = client.state("waiting")
        assert (
            review["checkpoint"] == "build" and "build" in review["prompt"]["actions"]
        )
        assert not data.checks and not data.builds
        client.press("build")
        execution = client.state("waiting")
        assert "recheck" in execution["prompt"]["actions"]
        assert execution["plan"]["selected_experiment_id"] == "B"
        assert len(data.turns) == baseline and data.extracts == 1 and not data.commands
        assert len(data.builds) == len(data.checks) == 1
        assert (
            next(folder.glob("previous-*/agent_events.jsonl")).read_text(
                encoding="utf8"
            )
            == "synthetic-only-test"
        )
        assert (
            before_plan
            == (
                client.job.workspace / "planning" / "reproduction_plan.json"
            ).read_bytes()
        )
        client.press("finish")
        assert client.state("finished")["checkpoint"] == "execution"


def test_path_changed_while_waiting_cannot_be_approved(request):
    data = request.getfixturevalue("mock_team")
    _reply(data.job, "plan")
    _reply(data.job, "approve", "B")
    _reply(data.job, "environment")
    _at(data.job, "waiting")
    path = data.job.workspace / "environment" / "environment_plan.json"
    doc = json.loads(path.read_bytes())
    doc["build_context"] = "../../repositories/wrong"
    save_json(path, doc)
    _reply(data.job, "build")
    state = _at(data.job, "error")
    assert state["blocker"] == "repository" and not data.builds and not data.commands


@pytest.mark.parametrize("status", ["ready", "unavailable"])
def test_expired_connection_rechecked_locally(monkeypatch, tmp_path, status):
    from types import SimpleNamespace

    from app.studio.provision import windows

    tick = [0]
    item = windows.Inventory(windows=False, cli=tmp_path / "docker", context=("local",))
    monkeypatch.setattr(windows, "inventory", lambda: item)
    monkeypatch.setattr(windows, "time", SimpleNamespace(monotonic=lambda: tick[0]))
    monkeypatch.setattr(windows, "_last", None)
    calls = []
    results = iter(["ready", status, "ready"])

    def connection(candidate, progress):
        calls.append(candidate.context)
        return next(results)

    monkeypatch.setattr(windows.actions, "local_endpoint", lambda candidate: True)
    monkeypatch.setattr(windows.actions, "check", connection)
    job = Job(
        tmp_path,
        {
            "version": 0,
            "events": [],
            "status": "running",
            "source": "pdf",
            "checkpoint": "build",
        },
    )
    setup = SimpleNamespace(
        engine=windows, view=lambda **kw: {"system": windows.probe()}
    )
    assert recovery.local_ready(job, setup)
    tick[0] = 90
    assert recovery.local_ready(job, setup)
    assert len(calls) == 1
    tick[0] = 180
    assert recovery.local_ready(job, setup) is (status == "ready")
    assert len(calls) == 2
    if status != "ready":
        assert job.state["blocker"] == "connection"
        assert recovery.local_ready(job, setup)
        assert job.state["blocker"] is None
        assert len(calls) == 3
    assert not (tmp_path / "workspace").exists()
    assert windows.probe()["ready"]


def test_model_failure_has_no_paid_retry(request):
    data = request.getfixturevalue("mock_team")
    data.failed_builds = 1

    class Reject:
        def pop(self, *args):
            raise RuntimeError("secret-fixture")

    data.actions = Reject()
    _build(data)
    _reply(data.job, "repair")
    state = _at(data.job, "error")
    assert state["blocker"] == "provider" and len(data.turns) == 3
    assert state["build_progress"]["calls"] == 1 and len(data.builds) == 1
    assert "secret-fixture" not in str(state)
