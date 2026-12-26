"""Exercise the supported CLI composition roots without credentials, external services or Docker."""

from __future__ import annotations

import json
import shutil
import threading
import time
from types import SimpleNamespace

import httpx
import pymupdf
import pytest

from app.models import PaperMetadata, PaperReport, RepoInspectionResult
from app.reproduction import EnvironmentBuildResult, RunResult
from app.reproduction.models import BaseImagePreflightResult
from app.studio import team
from app.studio.jobs import Conflict, Jobs

REPO = "https://github.com/example/studio-fixture"


def _plan():
    options = [
        {
            "candidate_id": key,
            "experiment_name": f"{key} score",
            "dataset": f"dataset-{key}",
            "dataset_plan": {"mode": "local", "filename": key + ".csv"},
            "recommendation_score": score,
            "recommendation_reason": f"fixture {key}",
            "metric": {
                "name": f"score-{key}",
                "paper_value": score,
                "paper_value_text": str(score),
                "evidence": [{"locator": f"Table {key}"}],
            },
        }
        for key, score in [("A", 0.9), ("B", 0.8)]
    ]
    return {
        "paper_title": "Fixture",
        "repository_url": REPO,
        "repository_status": "unknown",
        "experiment_name": "A score",
        "selection_reason": "fixture",
        "metric": options[0]["metric"],
        "experiment_candidates": options,
        "tolerance_relative": 0.01,
        "tolerance_reason": "fixture",
        "success_definition": "within 1%",
        "steps": [{"id": "1", "goal": "fit"}],
    }


def _at(job, expected):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        state = job.snapshot()
        if state["status"] == expected:
            return state
        if state["status"] != "running" and expected != "stopped":
            pytest.fail(
                str((expected, state["status"], state["error"], state["prompt"]))
            )
        time.sleep(0.005)
    pytest.fail(f"Timed out waiting for {expected} at {job.snapshot()['stage']}")


def _reply(job, action, value=""):
    state = _at(job, "waiting")
    prompt = state["prompt"]
    assert action in prompt["actions"], prompt
    job.decide({"action": action, "value": value, "prompt": prompt["id"]})
    return prompt["id"]


@pytest.fixture
def mock_team(tmp_path, monkeypatch):
    """Real project model conversion with deterministic fake model and Docker boundaries."""
    repository = tmp_path / "repo"
    repository.mkdir()
    (repository / "train.py").write_text("# fixture\n", encoding="utf-8")
    inspection = RepoInspectionResult(
        repo_url=REPO, run_commands=["python train.py --epochs 3"]
    )
    report = PaperReport(
        paper=PaperMetadata(title="Fixture"),
        selected_repo_url=REPO,
        repo_inspection=inspection,
    )
    context = SimpleNamespace(report=report, repository_path=repository)
    data = SimpleNamespace(
        plan=_plan(),
        turns=[],
        actions=[],
        commands=[],
        builds=[],
        docker=True,
        result="success",
        log="score-B=0.795",
    )

    def fake_model(prompt, output, session):
        data.turns.append((session, prompt))
        if session.startswith("plan-"):
            return json.dumps(data.plan)
        if session.startswith("env-plan-"):
            (output / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
            return json.dumps(
                {
                    "base_image": "python:3.12",
                    "workdir": "/workspace",
                    "build_context": ".",
                    "smoke_commands": ["python --version"],
                }
            )
        action = data.actions.pop(0) if data.actions else {"action": "docker_build"}
        return json.dumps(dict(reason="fixture", **action))

    data.fake_model = fake_model
    data.repository = repository
    agent = team.cli.PaperAnalysisAgent(runner=fake_model, job_root=tmp_path)
    original_capacity = team.capacity
    data.runner = original_capacity()["runner"]
    data.metrics = original_capacity()["metrics"]
    monkeypatch.setattr(
        team,
        "capacity",
        lambda: {
            "docker": data.docker,
            "runner": data.runner,
            "metrics": data.metrics,
            "dsh": True,
            "git": True,
            "model": "fixture",
        },
    )
    monkeypatch.setattr(
        team.cli,
        "preflight_base_image",
        lambda **kwargs: BaseImagePreflightResult(
            base_image="python:3.12", status="local", detail="fixture"
        ),
    )
    monkeypatch.setattr("app.reproduction.agent._local_docker_images", list)

    def fake_build(path, tag):
        data.builds.append((path / "Dockerfile").read_text(encoding="utf-8"))
        (path / "build.log").write_text("fixture build", encoding="utf-8")
        if len(data.builds) <= getattr(data, "failed_builds", 0):
            return EnvironmentBuildResult(
                status="failed",
                image_tag=tag,
                exit_code=1,
                log_path="build.log",
                error_summary="fixture build failed",
            )
        return EnvironmentBuildResult(
            status="success", image_tag=tag, exit_code=0, log_path="build.log"
        )

    monkeypatch.setattr("app.reproduction.agent.build_docker_image", fake_build)
    monkeypatch.setattr(
        "app.reproduction.agent.verify_environment_build", lambda *args: None
    )
    if data.runner:

        def fake_run(self, *, request):
            data.commands.append(request.command)
            path = tmp_path / f"fixture-{len(data.commands)}.log"
            path.write_text(data.log, encoding="utf-8")
            return RunResult(
                status=data.result,
                command=request.command,
                stdout_path=str(path),
                exit_code=0 if data.result == "success" else 1,
            )

        monkeypatch.setattr(team.cli.DockerSandboxRunner, "run", fake_run)

    def start_fixture(job):
        folder = job.directory / "repositories" / "studio-fixture"
        context.repository_path = shutil.copytree(repository, folder)
        job.update(repository=REPO, folder=folder.name)
        team.plan_and_run(job, agent, context, "fixture paper text")

    data.job = Jobs(tmp_path / "jobs").start(
        "fixture",
        "Fixture",
        start_fixture,
    )
    yield data
    if data.job.snapshot()["status"] in ("waiting", "running"):
        data.job.stop()
        _at(data.job, "stopped")


def _build(env):
    _reply(env.job, "plan")
    _reply(env.job, "approve", "B")
    _reply(env.job, "environment")
    _reply(env.job, "build")


def _provide_data(job):
    dataset = job.workspace / "dataset"
    dataset.mkdir(exist_ok=True)
    (dataset / "B.csv").write_text("value\n2\n", encoding="utf-8")


def test_change_candidate_and_confirm_once(mock_team):
    data = mock_team
    job = data.job
    canonical = job.workspace / "planning/reproduction_plan.json"
    _reply(job, "plan")
    pending = _at(job, "waiting")
    assert pending["plan"]["selected_experiment_id"] == "A"
    assert not canonical.exists()
    stale = _reply(job, "revise", "switch task")
    revised = _at(job, "waiting")
    assert revised["revision"] == 2
    assert "switch task" in data.turns[-1][1]
    assert not canonical.exists()
    with pytest.raises(Conflict):
        job.decide({"action": "approve", "value": "A", "prompt": stale})
    _reply(job, "approve", "B")
    _reply(job, "environment")
    assert (
        json.loads(canonical.read_text(encoding="utf-8"))["selected_experiment_id"]
        == "B"
    )
    assert not data.builds
    _reply(job, "build")
    current = _at(job, "waiting")
    assert len(data.builds) == 1
    assert not data.commands
    details = current["execution"]
    assert details["dataset"]["target_relative_path"] == "dataset/B.csv"
    spec = json.loads(
        (job.workspace / "planning/spec.json").read_text(encoding="utf-8")
    )
    assert spec["experiment_name"] == "B score"
    assert spec["metric_targets"][0]["name"] == "score-B"
    assert details["runner"] == data.runner
    _provide_data(job)
    _reply(job, "recheck")
    _reply(job, "run")
    end = _at(job, "finished")
    assert end["result"]["dataset"]["status"] == "available"
    stages = {s["stage"]: s["status"] for s in end["result"]["stages"]}
    if data.metrics:
        assert end["result"]["status"] == "reproduced"
        assert stages["evaluation"] == stages["report"] == "completed"
        observation = end["result"]["observations"][0]
        assert observation["name"] == "score-B" and observation["value"] == 0.795
        assert observation["raw_text"] == data.log
        for filename in [
            "reproduction.json",
            "reproduction_report.md",
            "comparison.md",
        ]:
            assert (job.workspace / "reproduction" / filename).is_file()
    else:
        assert end["result"]["status"] == "incomplete"
        assert stages["evaluation"] == "not_configured"
        assert end["result"]["verdict"] is None
    if data.runner:
        assert stages["experiment"] == "completed"
        assert end["result"]["experiment_run"]["status"] == "success"
        assert [c[1] for c in data.commands] == ["--version", "train.py"]
    else:
        assert stages["experiment"] == "not_configured"
        assert data.commands == []
    assert (
        json.loads(
            (job.workspace / "reproduction/result.json").read_text(encoding="utf-8")
        )
        == end["result"]
    )


@pytest.mark.parametrize("fault", ["different_repo", "duplicate", "whitespace"])
def test_reject_inconsistent_generated_plan(mock_team, fault):
    data = mock_team
    if fault == "different_repo":
        data.plan["repository_url"] += "-other"
    else:
        data.plan["experiment_candidates"][1]["candidate_id"] = (
            "A" if fault == "duplicate" else " B "
        )
    _reply(data.job, "plan")
    assert _at(data.job, "error")["error"]
    assert not (data.job.workspace / "planning/reproduction_plan.json").exists()
    assert not data.builds


def test_stop_when_waiting_to_review(mock_team):
    _reply(mock_team.job, "plan")
    _at(mock_team.job, "waiting")
    mock_team.job.stop()
    _at(mock_team.job, "stopped")
    assert not (mock_team.job.workspace / "planning/reproduction_plan.json").exists()
    assert not mock_team.builds


def test_environment_human_response_and_updated_file(mock_team):
    data = mock_team
    data.failed_builds = 1
    data.actions = [
        {"action": "ask_human", "question": "Continue?"},
        {"action": "write_file", "path": "Dockerfile", "content": "FROM python:3.11"},
    ]
    _build(data)
    _reply(data.job, "repair")
    assert _at(data.job, "waiting")["prompt"]["text"] == "Continue?"
    _reply(data.job, "answer", "continue build")
    updated = _at(data.job, "waiting")
    assert "continue build" in data.turns[-1][1]
    assert len(data.turns) == 4
    assert "python:3.11" in updated["dockerfile"]
    assert len(data.builds) == 1
    _reply(data.job, "build")
    _reply(data.job, "finish")
    _at(data.job, "finished")
    assert len(data.builds) == 2
    assert not data.commands


def test_no_docker_keeps_environment(mock_team):
    data = mock_team
    data.docker = False
    _reply(data.job, "plan")
    _reply(data.job, "approve", "B")
    _reply(data.job, "environment")
    last = _at(data.job, "finished")
    assert "Docker" in last["events"][-1]["text"]
    assert "result" not in last
    assert not data.builds


def test_missing_dataset_blocks_execution(mock_team):
    _build(mock_team)
    blocked = _at(mock_team.job, "waiting")
    assert "run" not in blocked["prompt"]["actions"]
    with pytest.raises(ValueError):
        mock_team.job.decide({"action": "run", "prompt": blocked["prompt"]["id"]})
    assert not mock_team.commands


def test_explicit_end_before_plan(mock_team):
    _reply(mock_team.job, "finish")
    _at(mock_team.job, "finished")
    assert not mock_team.turns
    assert not mock_team.builds


def test_stop_during_human_question(mock_team):
    mock_team.failed_builds = 1
    mock_team.actions = [{"action": "ask_human", "question": "Continue?"}]
    _build(mock_team)
    _reply(mock_team.job, "repair")
    _at(mock_team.job, "waiting")
    mock_team.job.stop()
    _at(mock_team.job, "stopped")
    assert len(mock_team.builds) == 1


@pytest.mark.parametrize("log", ["score-B=0.76", "unrelated=0.8"])
def test_metric_branch_obeys_tolerance_and_missing_evidence(mock_team, log):
    data = mock_team
    data.log = log
    _build(data)
    _at(data.job, "waiting")
    _provide_data(data.job)
    _reply(data.job, "recheck")
    _reply(data.job, "run")
    output = _at(data.job, "finished")["result"]
    if not data.metrics:
        assert output["status"] == "incomplete"
        assert not output["observations"] and not output["verdict"]
    elif log.startswith("score-B"):
        assert output["status"] == "not_reproduced"
        comparison = output["verdict"]["comparisons"][0]
        assert comparison["relative_error"] == pytest.approx(0.05)
        assert comparison["within_tolerance"] is False
        assert "1%" in comparison["reason"]
    else:
        assert output["status"] == "failed"
        assert not output["observations"] and not output["verdict"]


def test_failed_smoke_never_runs_experiment(mock_team):
    data = mock_team
    data.result = "timeout"
    _build(data)
    _provide_data(data.job)
    _reply(data.job, "run")
    if data.runner:
        _reply(data.job, "finish")
        assert len(data.turns) == 2
        output = json.loads(
            (data.job.workspace / "reproduction/result.json").read_bytes()
        )
    else:
        output = _at(data.job, "finished")["result"]
    assert output["experiment_run"] is None
    assert output["verdict"] is None
    if data.runner:
        assert output["status"] == "failed"
        assert output["smoke_runs"][0]["status"] == "timeout"
        assert len(data.commands) == 1
    else:
        assert output["status"] == "incomplete"
        assert data.commands == []


def test_ui_http_plan_and_download(mock_team, monkeypatch, tmp_path):
    """Loopback requests with a real test PDF and no outbound calls or local processes."""
    from app.repo_discovery import GitHubRepoDiscovery
    from app.studio.provision import model
    from app.studio.server import Studio

    data = mock_team
    _reply(data.job, "finish")
    _at(data.job, "finished")
    (data.repository / "README.md").write_text(
        "```bash\npython train.py --epochs 3\n```\n", encoding="utf-8"
    )

    def fake_extract(prompt, path, session):
        if path.name == "workspace":
            return PaperReport(paper=PaperMetadata(title="Fixture")).model_dump_json()
        return data.fake_model(prompt, path, session)

    monkeypatch.setattr(model, "agent_kwargs", lambda: {"runner": fake_extract})
    monkeypatch.setattr(
        GitHubRepoDiscovery,
        "acquire",
        lambda self, *, repo_url: shutil.copytree(
            data.repository, self.repository_root / "studio-fixture"
        ),
    )
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((30, 40), "Fixture study for Paper2Run\n" + REPO)
        binary = pdf.tobytes()
    with Studio(
        0, root=tmp_path / "http-jobs", evaluation=tmp_path / "no-evaluation"
    ) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}",
                trust_env=False,
                headers={"X-Paper2Run": "studio"},
            ) as client:
                key = (
                    client.post("/api/jobs/dsh", content=binary)
                    .raise_for_status()
                    .json()["id"]
                )
                current = server.jobs.jobs[key]
                api = f"/api/jobs/{key}"

                def press(action, value=""):
                    _at(current, "waiting")
                    state = client.get(api).raise_for_status().json()
                    assert action in state["prompt"]["actions"]
                    payload = {
                        "action": action,
                        "value": value,
                        "prompt": state["prompt"]["id"],
                    }
                    client.post(api + "/decide", json=payload).raise_for_status()
                    return payload

                press("send")
                press("choose", REPO)
                press("plan")
                decision = press("approve", "B")
                assert client.post(api + "/decide", json=decision).status_code == 409
                press("environment")
                press("build")
                _at(current, "waiting")
                _provide_data(current)
                press("recheck")
                press("run")
                _at(current, "finished")
                state = client.get(api).raise_for_status().json()
                assert set(state["files"]) >= {"word", "markdown"}
                for key in (
                    "plan",
                    "spec",
                    "result",
                    "snapshot",
                    "comparison",
                    "conclusion",
                    "dockerfile",
                    "build",
                ):
                    assert client.get(api + "/files/" + key).status_code == 404
                assert current.state["plan"]["selected_experiment_id"] == "B"
                if data.metrics:
                    assert "0.795" in client.get(api + "/files/markdown").text
        finally:
            server.shutdown()
            thread.join(2)
