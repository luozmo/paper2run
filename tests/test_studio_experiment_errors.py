import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.studio import jobs, queueing, reader, reading, team
from app.studio.experiment_errors import InvalidProposal, describe
from test_studio_team import _plan


def test_correct_invalid_detail_without_losing_previous_turn(tmp_path, monkeypatch):
    plan = team.ReproductionPlan.model_validate(dict(_plan(), selected_experiment_id="A"))
    monkeypatch.setattr(reader, "materials", lambda *a: "paper")
    invalid = dict(metrics=[], expected_outputs=["curve"], repetitions={},
                   steps=[{"id": "1"}], success_definition="curve",
                   tolerance_relative=0.01, tolerance_reason="unused")
    valid = dict(invalid, steps=[{"id":"1","goal":"measure"}])
    feedback = []
    agent = Mock()
    agent._runner.side_effect = ["truncated", json.dumps(invalid), json.dumps(valid)]
    result, _ = reader.detail(agent, None, "", plan, tmp_path, feedback=feedback.append)
    assert result.steps[0].goal == "measure"
    assert "JSON" in feedback[0] and "steps.0.goal" in feedback[1]
    assert "steps.0.goal" in agent._runner.call_args.args[0]
    agent._runner.side_effect = None
    agent._runner.return_value = json.dumps(invalid)
    with pytest.raises(InvalidProposal, match="steps.0.goal"):
        reader.detail(agent, None, "", plan, tmp_path)


@pytest.mark.parametrize("exc", [
    RuntimeError("python run.py --json " + "details " * 60),
    KeyError("unexpected_field"), InvalidProposal("steps.0.goal 缺少必填项"),
])
def test_queue_keeps_failure_stage_and_details(tmp_path, monkeypatch, exc):
    state = dict(source="pdf", plan=_plan(), status="running", version=0, events=[],
                 experiment_notes={"A":{"needs_detail":True}})
    state["queue"] = queueing.new_queue(state, ["A"])
    job = jobs.Job(tmp_path, state)
    job.current = jobs.Run(job)
    monkeypatch.setattr(team, "prepare_selected", Mock(side_effect=exc))
    monkeypatch.setattr(reading, "publish", Mock())
    queueing.drive(job, None, None, SimpleNamespace(report=None))
    loaded = json.loads((tmp_path / "state.json").read_bytes())
    row = queueing.view(loaded)["rows"][0]
    assert "单项方案" in row["reason"] and "尚未启动训练" in row["reason"]
    assert row["failure"]["kind"] == type(exc).__name__
    assert str(exc)[:10] in row["failure"]["diagnostic"]
    assert "核对数据或环境" not in row["reason"]
    assert "failure" not in queueing.new_queue(loaded, ["A"])["rows"]["A"]


def test_no_secrets_in_queue_diagnostics():
    result = describe(RuntimeError(r"python C:\private\script.py https://private/?key=private token=private"), "实验执行")
    assert "private" not in str(result)
    assert "python" in result["diagnostic"]


def test_pinned_checkout_verification_is_same_for_child(tmp_path):
    from app.studio import repository
    rev = "1" * 40
    name = "org--sample-" + rev[:12]
    repo = tmp_path / "repositories" / name
    repo.mkdir(parents=True)
    state = dict(id="test", repository="https://github.com/org/sample", commit=rev,
                 checkout=dict(project="org/sample", revision=rev, kind="snapshot", folder=name),
                 folder=name)
    job = jobs.Job(tmp_path, state)
    child = queueing.Experiment(job, dict(id="A", batch="a"*32), team.ReproductionPlan.model_validate(_plan()), None)
    assert repository.verify(child, expected=repo) == repository.verify(job)
    child.state["commit"] = "2" * 40
    with pytest.raises(repository.RepositoryProblem):
        repository.verify(child, expected=repo)
