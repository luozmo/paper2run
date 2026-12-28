import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.reproduction.models import ExperimentSpec, MountSpec
from app.studio import agent_run, agent_sources


def session(tmp_path, monkeypatch, agent, image="example", docker="docker"):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "score.py").write_text(
        "import pathlib\nn=int(pathlib.Path('parameter').read_text())\nprint('sum =',sum(range(n)))\n"
    )
    job = SimpleNamespace(
        workspace=tmp_path,
        state={"image_id": image},
        check=lambda: None,
        log=Mock(),
        current=SimpleNamespace(register_cancel=None),
    )
    plan = SimpleNamespace(
        experiment_name="sum of first N",
        dataset=None,
        targets=[SimpleNamespace(name="sum", unit="")],
        expected_outputs=[],
    )
    spec = ExperimentSpec(
        experiment_name="sum",
        image_tag=image,
        mounts=[
            MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)
        ],
    )
    monkeypatch.setattr("app.studio.team._require_image", lambda *_: image)
    return agent_run.Session(
        job, agent, repo, spec, plan, SimpleNamespace(run_commands=[]), docker
    )


class _Captured(Exception):
    """Stop at the model or container boundary without making an external call."""


@pytest.mark.parametrize(
    "prefix",
    [
        "python",
        pytest.param(
            "python -u",
            marks=pytest.mark.xfail(strict=True, raises=ValueError, reason="Python -u rejected"),
        ),
        pytest.param(
            "OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=1 PYTHONHASHSEED=0 python -u",
            marks=pytest.mark.xfail(strict=True, raises=ValueError, reason="20NG launch rejected"),
        ),
    ],
)
def test_launch_reaches_runner(tmp_path, monkeypatch, prefix):
    current = session(tmp_path, monkeypatch, Mock())
    current.runner.run = Mock(side_effect=_Captured)
    with pytest.raises(_Captured):
        current.run({"run": f"{prefix} score.py"}, {"internal": False, "count": 1}, 0)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="First prompt omits run mode")
def test_first_prompt_distinguishes_run_mode(tmp_path, monkeypatch):
    from app.studio import queueing

    agent = Mock()
    agent.run_agent_turn.side_effect = _Captured
    current = session(tmp_path, monkeypatch, agent)
    child = current.job
    child.index = "example"
    child.current.started = True
    child.state["consent"] = agent._runner.revision
    context = SimpleNamespace(
        repository_path=current.repo, report=SimpleNamespace(repo_inspection=SimpleNamespace(run_commands=[]))
    )
    monkeypatch.setattr(queueing, "_prepare", lambda *args: current.spec)
    monkeypatch.setattr(queueing, "_save_queue", lambda *args: None)
    monkeypatch.setattr(queueing.environments, "candidates", lambda *args: [])
    monkeypatch.setattr("app.studio.team._docker_path", lambda setup: "docker")

    def prompt(quick):
        row = dict(quick=quick, policy=dict(count=10, internal=False), runs=[], managed=True)
        queue = dict(rows={child.index: row}, pause=False)
        child.parent = SimpleNamespace(state={"queue": queue}, check=lambda: None)
        with pytest.raises(_Captured):
            queueing._run_item(child.parent, child, current.plan, context, None, agent, queue, row)
        return agent.run_agent_turn.call_args.args[0]

    once, paper = prompt(True), prompt(False)
    assert once != paper, "Both modes sent identical first requests to the experiment agent"


def test_new_session_preserves_history(tmp_path, monkeypatch):
    agent = Mock()
    original = session(tmp_path, monkeypatch, agent)
    original.remember({"run": "python score.py"}, "missing training input")
    resumed = session(tmp_path, monkeypatch, agent)
    agent.run_agent_turn.return_value = json.dumps({"stop": "无法获得实验数据。", "evidence": "已核实来源", "barrier": "需要数据持有者许可"})
    with pytest.raises(RuntimeError, match="无法获得实验数据"):
        resumed.measure({}, 0)
    assert "missing training input" in agent.run_agent_turn.call_args.args[0]


@pytest.mark.parametrize(
    "url",
    [
        "file:///a",
        "https://localhost/x",
        "https://github.com@localhost/a",
        "https://unrelated.example.org",
    ],
)
def test_public_fetch_no_unapproved_origin(url):
    with pytest.raises(ValueError):
        agent_sources._check(url)


@pytest.mark.parametrize(
    "output,expected",
    [
        ("Val F1: 0.9999", None),
        ("Test F1: 0.7352", 73.52),
        ("Test F1: 73.52%", 73.52),
        ("Test F1: 0.3\nTest F1: 0.4", None),
    ],
)
def test_test_metric_only(tmp_path, output, expected):
    path = tmp_path / "stdout.log"
    path.write_text(output)
    result = SimpleNamespace(stdout_path=str(path), stderr_path=None, log_path=None)
    reading = agent_run.runner_metric(
        SimpleNamespace(name="平均测试 Micro F1", unit="%"), result
    )
    assert (reading.value if reading else None) == expected


@pytest.mark.skipif(
    not os.getenv("P2R_TEST_IMAGE"), reason="requires a local Python image"
)
def test_real_agent_feedback_and_repeat(tmp_path, monkeypatch):
    from app.studio.provision import windows

    agent = Mock()
    replies = iter(
        [
            {"run": "python score.py"},
            {"run": "python score.py", "prepare": "open('parameter','w').write('11')"},
        ]
    )
    agent.run_agent_turn.side_effect = lambda *args: json.dumps(next(replies))
    current = session(
        tmp_path, monkeypatch, agent, os.environ["P2R_TEST_IMAGE"], windows.docker_bin()
    )
    policy = {"internal": False, "count": 2, "seeds": []}
    first, method = current.measure(policy, 0)
    assert "FileNotFoundError" in agent.run_agent_turn.call_args.args[0]
    second, _ = current.measure(policy, 1, method)
    assert first["value"] == second["value"] == 55
    assert agent.run_agent_turn.call_count == 2
    assert not (current.repo / "parameter").exists()
