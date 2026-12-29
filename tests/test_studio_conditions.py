"""Conditions share a research question, not a sample population."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
import json
import pytest

from app.studio import conditions, queueing, agent_run, findings, team
from test_studio_agent_run import session


def test_subset_and_resume():
    state = dict(plan=dict(experiment_candidates=[dict(candidate_id="Q")]),
                 experiment_notes={"Q": dict(conditions={"C1":"north","C2":"south","C3":"east"})})
    for invalid in ({"Q":[]}, {"Q":["C5"]}, {"bad":["C2"]}):
        with pytest.raises(ValueError):
            queueing.new_queue(state, ["Q"], choices=invalid)
    state["queue"] = queueing.new_queue(state, ["Q"], choices={"Q":["C1","C3"]})
    row = state["queue"]["rows"]["Q"]
    row["runs"].append(dict(condition="C1", repetition=1))
    resume = queueing.new_queue(state, ["Q"])["rows"]["Q"]
    assert conditions.next_round(resume, 2) == (0, {"C3":"east"})
    with pytest.raises(ValueError):
        queueing.new_queue(state, ["Q"], choices={"Q":["C3"]})
    resume["runs"].append(dict(condition="C3", repetition=1))
    assert conditions.next_round(resume, 2) == (1, row["conditions"])
    resume.update(status="done")
    state["queue"]["rows"]["Q"] = resume
    extended = queueing.new_queue(state, ["Q"], choices={"Q":["C2"]})["rows"]["Q"]
    assert conditions.next_round(extended, 1) == (0, {"C2":"south"})


def test_same_metric_aggregates_only_within_condition():
    runs = [dict(condition=k, method=k, measurements=[dict(name="loss", value=v, unit="")])
            for k,v in [("C1",2),("C2",10),("C1",4),("C2",18)]]
    row = dict(runs=runs,policy=dict(count=2,aggregate="mean",spread="sample"))
    data = findings.collect(row, NS(targets=[]))
    assert [(d["condition"],d["value"]) for d in data] == [("C1",3),("C2",14)]


@pytest.mark.parametrize("scenario", ["batch", "partial", "commands"])
def test_one_agent_can_batch_or_repair_only_missing(tmp_path,monkeypatch,scenario):
    agent = Mock()
    obj = session(tmp_path, monkeypatch, agent)
    obj.plan.success_definition = "compare both measurements"
    obj.plan.targets = []
    child = obj.job
    parent = NS(check=Mock())
    row = dict(policy={"count":1,"internal":False,"aggregate":"single"}, runs=[],
               image="example", conditions={"C1":"north", "C2":"south"})
    prepare = Mock(return_value=obj.spec)
    monkeypatch.setattr(queueing, "_prepare", prepare)
    monkeypatch.setattr(queueing.environments, "candidates", lambda *a: [])
    monkeypatch.setattr(team, "_docker_path", lambda *a: "docker")
    monkeypatch.setattr(queueing, "_save_queue", Mock())
    monkeypatch.setattr(agent_run, "Session", Mock(return_value=obj))
    def run(request):
        path=tmp_path / ("run"+str(obj.runner.run.call_count))
        path.mkdir()
        first = scenario == "partial" and obj.runner.run.call_count==1
        measured = ["C1","C2"] if scenario=="batch" else [f"C{obj.runner.run.call_count}"]
        (path/"measurements.json").write_text(json.dumps([
            dict(condition=k,name="loss",value=int(k[1]),files=["unsupported.pt"]) for k in measured]))
        return NS(status="failed" if first else "success",exit_code=int(first),stdout_path=None,
                  stderr_path=None,output_dir=str(path), log_path=str(path/"run.json"))
    obj.runner.run = Mock(side_effect=run)
    def answer(prompt, workspace, action):
        if action == "result-interpretation":
            return '{"sections":[]}'
        info = json.loads(prompt.splitlines()[-1])
        if scenario == "commands":
            return json.dumps({"tools":[{"run":"python score.py","conditions":[k]} for k in ("C1","C2")]})
        if obj.runner.run.call_count:
            assert list(info["comparison"]["pending"]) == ["C2"]
            assert info["comparison"]["saved"][0]["condition"]=="C1"
        return json.dumps({"tools":[{"run":"python score.py"}]})
    agent.run_agent_turn.side_effect = answer
    queueing._run_item(parent,child,obj.plan,NS(repository_path=obj.repo,report=NS(repo_inspection=None)),
                       None,agent,{"pause":False},row)
    prepare.assert_called_once()
    agent_run.Session.assert_called_once()
    assert obj.runner.run.call_count == (1 if scenario=="batch" else 2)
    if scenario == "commands":
        assert sum(call.args[2]=="experiment" for call in agent.run_agent_turn.call_args_list) == 1
    assert row["status"]=="done" and not row["mixed"]
    assert [p["condition"] for p in row["runs"]]==["C1","C2"]
    assert [m["value"] for m in row["measurements"]]==[1,2]
