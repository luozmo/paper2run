import json
import time

import pytest

from app.studio import quartet
from app.studio.jobs import Conflict, Jobs


def wait(job, status):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        state = job.snapshot()
        if state["status"] == status:
            return state
        assert state["status"] != "error", state["error"]
        time.sleep(0.01)
    pytest.fail(job.snapshot())


@pytest.mark.parametrize("key", list("ABCD"))
def test_reference_choice(tmp_path, key):
    jobs = Jobs(tmp_path)
    job = jobs.start("quartet", quartet.TITLE, quartet.start)
    state = wait(job, "waiting")
    assert not (job.workspace / "reproduction").exists()
    with pytest.raises(ValueError):
        job.decide({"prompt": state["prompt"]["id"], "action": "approve", "value": "E"})
    choice = {"prompt": state["prompt"]["id"], "action": "approve", "value": key}
    job.decide(choice)
    with pytest.raises(Conflict):
        job.decide(choice)
    result = wait(job, "finished")
    spec = json.loads(
        (job.workspace / "planning/spec.json").read_text(encoding="utf-8")
    )
    assert (
        spec["experiment_name"]
        == result["plan"]["experiment_name"]
        == quartet.NAMES[ord(key) - 65]
    )
    assert spec["metric_targets"] == [result["plan"]["metric"]]
    assert result["plan"]["selected_experiment_id"] == key
    assert result["fit"]["回归斜率"] == pytest.approx(0.5, abs=0.0005)
    assert Jobs(tmp_path).list()[0]["status"] == "finished"


def test_stale_answer_and_stop(tmp_path):
    jobs = Jobs(tmp_path)
    job = jobs.start("quartet", quartet.TITLE, quartet.start)
    prompt = wait(job, "waiting")["prompt"]["id"]
    with pytest.raises(Conflict):
        jobs.start("second", "", lambda job: None)
    job.decide({"prompt": prompt, "action": "revise", "value": "r2/0.2"})
    new = wait(job, "waiting")
    assert new["plan"]["metric"]["name"] == "决定系数 R²"
    assert new["plan"]["selected_experiment_id"] is None
    assert new["plan"]["tolerance_relative"] == 0.002
    with pytest.raises(Conflict):
        job.decide({"prompt": prompt, "action": "approve", "value": "B"})
    assert Jobs(tmp_path).list()[0]["status"] == "interrupted"
    job.stop()
    wait(job, "stopped")
    assert not (job.workspace / "reproduction").exists()
