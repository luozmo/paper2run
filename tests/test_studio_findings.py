import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_studio_agent_run import session

from app.reproduction.models import MetricTarget, ReproductionPlan
from app.studio import findings, queueing
from test_studio_team import _plan


def target(name, value):
    return MetricTarget(
        name=name,
        paper_value=value,
        paper_value_text=str(value),
        evidence=[{"locator": "table"}],
    )


def test_plan_with_no_score_and_multiple_targets():
    plan = _plan()
    plan.pop("metric")
    for item in plan["experiment_candidates"]:
        item.pop("metric")
        item["expected_outputs"] = ["预测效果图"]
    obj = ReproductionPlan.model_validate(plan)
    assert obj.targets == []
    assert obj.experiment_candidates[0].expected_outputs == ["预测效果图"]
    obj.metrics = [target("precision", 0.85), target("recall", 0.7)]
    rows = [
        {
            "measurements": [
                dict(name="precision", unit="", value=0.8),
                dict(name="recall", unit="", value=0.68),
            ]
        },
        {"measurements": [dict(name="precision", unit="", value=0.9)]},
    ]
    result = findings.collect(
        {"runs": rows, "policy": dict(count=2, aggregate="mean")}, obj
    )
    assert result[0]["value"] == pytest.approx(0.85)
    assert result[1]["value"] is None
    assert result[1]["values"] == [0.68, None]


def test_no_analysis_preserves_evidence():
    model = Mock()
    model.run_agent_turn.side_effect = RuntimeError()
    plan = SimpleNamespace(
        experiment_name="example",
        success_definition="test",
        expected_outputs=[],
        targets=[],
    )
    row = dict(runs=[dict(files=[])], measurements=[], policy={})
    s = SimpleNamespace(agent=model, remaining=1, job=Mock(), last={})
    assert findings.interpret(s, row, plan) == []
    model.run_agent_turn.side_effect = None
    model.run_agent_turn.return_value = (
        '{"sections":[{"title":"观察","body":"有两个输出","metrics":[9]}]}'
    )
    assert findings.interpret(s, row, plan) == [
        dict(title="观察", body="有两个输出", metrics=[])
    ]


def test_single_to_paper_continues_same_run():
    plan = _plan()
    candidate = plan["experiment_candidates"][0]
    key = candidate["candidate_id"]
    state = dict(
        plan=plan,
        experiment_notes={key: {"repetitions": dict(count=4, aggregate="mean")}},
    )
    state["queue"] = queueing.new_queue(state, [key], mode="once")
    row = state["queue"]["rows"][key]
    assert row["quick"]
    row.update(status="done", runs=[dict(value=2.6)], summary={"value": 2.6})
    resumed = queueing.new_queue(state, [key], mode="paper")["rows"][key]
    assert not resumed["quick"] and resumed["runs"] == row["runs"]
    assert resumed["policy"]["count"] == 4 and resumed["batch"] == row["batch"]
    assert not resumed.get("summary")


@pytest.mark.skipif(not os.getenv("P2R_TEST_IMAGE"), reason="offline Docker")
def test_user_defined_file_format(tmp_path, monkeypatch):
    from app.studio.provision import windows

    agent = Mock()
    s = session(
        tmp_path, monkeypatch, agent, os.environ["P2R_TEST_IMAGE"], windows.docker_bin()
    )
    s.plan.targets = []
    (s.repo / "score.py").write_text("open('out.custom','w').write('length|3|6|9')")
    collect = """import json
values=[float(x) for x in open('out.custom').read().split('|')[1:]]
json.dump([dict(name='mean length',value=sum(values)/len(values),unit='cm')],open('/outputs/measurements.json','w'))
open('/outputs/example.txt','w').write(str(values))"""
    agent.run_agent_turn.return_value = json.dumps(
        {"run": "python score.py", "collect": collect}
    )
    record, _ = s.measure(dict(internal=False, count=1), 0)
    assert record["measurements"] == [
        dict(name="mean length", unit="cm", value=6, derived=True)
    ]
    assert record["files"][0]["name"] == "example.txt"


@pytest.mark.parametrize("numeric", [True, False])
@pytest.mark.skipif(not os.getenv("P2R_TEST_IMAGE"), reason="offline Docker")
def test_real_output_without_required_metric(tmp_path, monkeypatch, numeric):
    from app.studio.provision import windows

    agent = Mock()
    agent.run_agent_turn.return_value = '{"run":"python score.py"}'
    s = session(
        tmp_path, monkeypatch, agent, os.environ["P2R_TEST_IMAGE"], windows.docker_bin()
    )
    s.plan.targets = (
        [target("precision", 0.85), target("recall", 0.7)] if numeric else []
    )
    script = "open('/outputs/predictions.csv','w').write('sample,class\\n1,A\\n')"
    script += "\nimport base64\nopen('/outputs/sample.png','wb').write(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='))"
    if numeric:
        script += "\nprint('precision=0.82 recall=0.73')"
    (s.repo / "score.py").write_text(script)
    record, _ = s.measure(dict(internal=False, count=1), 0)
    assert [m["value"] for m in record["measurements"]] == (
        [0.82, 0.73] if numeric else []
    )
    record["files"].sort(key=lambda f: f["name"])
    assert record["files"][0]["name"] == "predictions.csv"
    assert ("value" in record) == numeric
    batch = "a" * 32
    job = SimpleNamespace(
        snapshot=lambda: dict(
            queue=dict(rows={"a": {"batch": batch, "runs": [record]}})
        )
    )
    monkeypatch.setattr(queueing, "_folder", lambda *_: tmp_path)
    assert findings.attachment(job, batch, 0, 0)[0].startswith(b"sample,class")
    assert findings.attachment(job, batch, 0, 1)[1] == "image/png"
    record["files"][0]["name"] = "../stdout.log"
    with pytest.raises(KeyError):
        findings.attachment(job, batch, 0, 0)
