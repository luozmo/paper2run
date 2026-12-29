from types import SimpleNamespace
from unittest.mock import Mock
import json
import threading

import pytest

from app.studio import budget, agent_run
from test_studio_agent_run import session


def paper():
    state = {
        "model_calls": 31, "model_call_limit": 32, "experiment_call_limit": 1,
        "experiment_calls": {"one": 31},
        "queue": {"phase": "running", "current": "one", "reserved": 1},
    }
    return SimpleNamespace(state=state, gate=threading.RLock(), update=state.update,
                           current=SimpleNamespace(attempt_calls=0))


def test_last_turn_can_still_recover_and_run(tmp_path, monkeypatch):
    agent = Mock()
    s = session(tmp_path, monkeypatch, agent)
    s.remember({"url": "unavailable"}, "HTTP 404")
    agent.run_agent_turn.side_effect = [
        json.dumps({"stop": "没有调用次数了"}),
        json.dumps(
            {"tools": [{"search": "related project"}, {"run": "python test.py"}]}
        ),
    ]
    s.run = Mock(return_value={"value": 1})
    fetch = Mock(return_value="alternate")
    monkeypatch.setattr(agent_run.agent_sources, "fetch", fetch)
    point, _ = s.measure({}, 0)
    assert point["value"] == 1
    fetch.assert_called_once()
    prompt = agent.run_agent_turn.call_args.args[0]
    assert "further_model_replies_after_this" not in prompt
    assert '"tools_available_this_reply": 5' in prompt
    assert "HTTP 404" in prompt


def test_calls_only_counted():
    job = paper()
    for _ in range(150):
        budget.charge(job)
    job.state["queue"]["current"] = "two"
    budget.charge(job)
    assert job.state["experiment_calls"] == {"one": 181, "two": 1}
    assert job.state["model_calls"] == 182


@pytest.mark.parametrize("bad", [0, None, True, 1, 600, "60", 60.0])
def test_reject_invalid_minutes(bad):
    with pytest.raises(ValueError):
        budget.minutes(bad)


def test_independent_deadlines(tmp_path, monkeypatch):
    from app.studio import jobs, queueing, reading, repository
    from test_studio_team import _plan

    now = [0]
    monkeypatch.setattr(budget, "time", SimpleNamespace(monotonic=lambda: now[0]))
    state = dict(plan=_plan(), status="running", version=0, experiment_minutes=10, events=[])
    state["queue"] = queueing.new_queue(state, ["A", "B"])
    job = jobs.Job(tmp_path, state)
    run = job.current = jobs.Run(job)
    context = SimpleNamespace(report=None, repository_path=tmp_path)
    monkeypatch.setattr(repository, "verify", lambda *a, **k: (tmp_path, {"revision":"r"}))
    monkeypatch.setattr(reading, "publish", Mock())
    seen = []
    def process(parent, child, plan, ctx, setup, agent, queue, row):
        seen.append(budget.seconds_left(run, 0))
        row["runs"].append({"value": 1})
        now[0] += 601 if row["id"] == "A" else 590
        run.check()
        row.update(status="done")
    monkeypatch.setattr(queueing, "_run_item", process)
    token = jobs.active_run.set(run)
    try:
        queueing.drive(job, None, None, context)
    finally:
        jobs.active_run.reset(token)
    rows = job.state["queue"]["rows"]
    assert seen == [600, 600] and now[0] > 600
    assert rows["A"]["status"] == "paused" and rows["A"]["runs"]
    assert "10 分钟" in rows["A"]["reason"]
    assert "已保存本次测量" in rows["A"]["reason"]
    rows["A"].update(timeout_report="上一次",agent_progress="旧进展")
    retry = queueing.new_queue(job.state, ["A"])["rows"]["A"]
    assert not retry.get("timeout_report") and not retry.get("agent_progress")
    assert rows["B"]["status"] == "done"
    assert run.deadline is None and not run.cancelled.is_set()


def test_timer_interrupts_active_work_only(tmp_path, monkeypatch):
    from app.studio import jobs
    job = jobs.Job(tmp_path, {})
    run = job.current = jobs.Run(job)
    monkeypatch.setattr(budget, "minutes", lambda limit: 0.1 / 60)
    interrupted = threading.Event()
    with pytest.raises(budget.ExperimentTimeout):
        with budget.experiment(run, 60):
            run.register_cancel(interrupted.set)
            assert interrupted.wait(2)
    run.check()
    assert run.cancel is None


def test_non_experiment_calls_not_limited_by_paper_history():
    job = paper()
    job.state["queue"]["phase"] = "finished"
    for _ in range(3):
        budget.charge(job)
    assert job.state["model_calls"] == 34
    assert job.current.attempt_calls == 0


def test_repeat_without_budget(tmp_path, monkeypatch):
    agent = Mock()
    s = session(tmp_path, monkeypatch, agent)
    s.run = Mock(return_value={"value": 1})
    assert s.measure({}, 0, {"run": "python test.py"})[0]["value"] == 1
    agent.run_agent_turn.assert_not_called()
