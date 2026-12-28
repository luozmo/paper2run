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
    s.remaining = 2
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
    assert '"further_model_replies_after_this": 0' in prompt
    assert '"tools_available_this_reply": 5' in prompt
    assert "HTTP 404" in prompt


def test_old_stop_text_cannot_claim_budget_exhaustion():
    from app.studio.queueing import public_row

    row = {
        "managed": True,
        "status": "failed",
        "reason": "缺少数据。已无剩余工具调用。",
    }
    assert public_row(row)["reason"] == "缺少数据。"
    assert "工具调用" in row["reason"]


def test_legacy_paper_can_continue_beyond_old_limit():
    job = paper()
    for _ in range(3):
        budget.charge(job)
    assert job.state["model_calls"] == 34
    assert job.state["experiment_calls"]["one"] == 34
    assert budget.available(job.current) == budget.EXPERIMENT - 3


def test_attempt_guard_does_not_block_other_experiments_or_manual_resume():
    job = paper()
    for _ in range(budget.EXPERIMENT):
        budget.charge(job)
    with pytest.raises(budget.Exhausted):
        budget.charge(job)
    for key in ("two", "one"):
        job.state["queue"]["current"] = key
        job.current.attempt_calls = 0
        assert budget.available(job.current) == budget.EXPERIMENT
        budget.charge(job)
    assert job.state["model_calls"] == 31 + budget.EXPERIMENT + 2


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
    s.remaining = 0
    s.run = Mock(return_value={"value": 1})
    assert s.measure({}, 0, {"run": "python test.py"})[0]["value"] == 1
    agent.run_agent_turn.assert_not_called()
