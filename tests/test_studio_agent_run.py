import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.reproduction.models import ExperimentSpec, MountSpec
from app.studio import agent_run, agent_sources
from app.studio import budget, findings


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
        model_dump=lambda **kwargs: {},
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


def test_local_paper_and_failed_build_survive_long_history(tmp_path, monkeypatch):
    obj = session(tmp_path, monkeypatch, Mock())
    (tmp_path / "paper_text.json").write_text(json.dumps({
        "path": "private", "pages": [{"text": "Methods"}, {"text": "AbC token=secret"}]
    }))
    obj.pages = agent_run.paper_pages(SimpleNamespace(parent=obj.job))
    assert obj._act({"paper": "abc"}, {}, 0)["pages"] == [2]
    excerpt = obj._act({"paper": 2, "offset": 3}, {}, 0)
    assert "secret" not in str(excerpt) and "private" not in str(excerpt)
    with pytest.raises(ValueError):
        obj._act({"paper": 0}, {}, 0)
    obj.remember({"environment":"new", "reason":"library"}, {"blocked":"environment","reason":"bad image"})
    obj.remember({"environment":0}, "switched")
    obj.remember({"read":"docs"}, "a" * 26000)
    info = obj._context({}, 0)
    assert len(info["previous"]) == 1
    assert "bad image" in info["activity"]["last_build_request"]["result"]


def test_timeout_records_real_output_and_clears_prelaunch_summary(tmp_path, monkeypatch):
    import time
    obj = session(tmp_path, monkeypatch, Mock())
    obj.job.current.deadline = time.monotonic() + 45
    obj.job.current.check = Mock()
    assert 0 < obj._context({}, 0)["request"]["remaining_seconds"] <= 45
    obj.publish_progress = Mock()
    output = tmp_path / "train.log"
    output.write_text("epoch 8")
    def interrupted(**kwargs):
        obj.job.check = Mock(side_effect=budget.ExperimentTimeout)
        return SimpleNamespace(status="cancelled", exit_code=None, stdout_path=output, stderr_path=None)
    monkeypatch.setattr(obj.runner, "run", interrupted)
    with pytest.raises(budget.ExperimentTimeout):
        obj.run({"run":"python score.py"}, {"count":1, "internal":False}, 0)
    obj.publish_progress.assert_called_with("")
    assert agent_run.read_attempts(obj.log)[-1]["result"]["stdout"] == "epoch 8"


def test_timeout_stage_and_fallback(tmp_path):
    from app.studio.timeout_report import evidence, explain
    session = SimpleNamespace(history=[{"action":{"run":"old"}, "result":{"deadline":True,"stage":"run"}}], start_index=1)
    row = {"runs":[], "agent_progress":"尚未启动"}
    assert "未记录" in evidence(session,row,0)["stage"]
    session.history.append({"action":{"environment":"new"},"result":{},"failure":"无法构建"})
    assert evidence(session,row,0)["latest_error"] == "无法构建"
    session.history.append({"action":{"run":"python example.py"},"result":{"deadline":True, "stage":"run", "stdout":"step 52"}})
    data = evidence(session,row,0)
    assert "已启动" in data["stage"] and not data["latest_error"]
    agent = Mock()
    agent.run_agent_turn.side_effect = RuntimeError("offline")
    assert not explain(agent,tmp_path,data)
    prompt = agent.run_agent_turn.call_args.args[0]
    assert "step 52" in prompt and "尚未启动" not in prompt


class _Captured(Exception):
    """Stop at the model or container boundary without making an external call."""


def test_inspection_summary_survives_offsets_and_resume(tmp_path, monkeypatch):
    agent = Mock()
    current = session(tmp_path, monkeypatch, agent)
    for n in range(15):
        current.remember({"python": f"print(open('train.py').read()[{n}:])"},
                         {"status": "success", "stdout": "x" * 3000})
    current.remember({"python": "print(u.find_spec('example'))"},
                     {"status":"success", "stdout":"None"})
    resumed = session(tmp_path, monkeypatch, agent)
    info = resumed._context({}, 0)
    assert len(info["previous"]) < 16
    assert info["activity"]["reassess"]
    assert ("train.py", 15) in info["activity"]["repeated_sources"]
    assert info["activity"]["dependency_check_records"]["example"] == 16
    resumed.remember({"environment": "new"}, "ready")
    assert not resumed._context({}, 0)["activity"]["reassess"]


@pytest.mark.parametrize("last", [None, {"status": "success", "stdout": "None"}])
def test_new_environment_without_prior_failure(tmp_path, monkeypatch, last):
    from app.studio import queueing as q, team
    agent = Mock()
    current = session(tmp_path, monkeypatch, agent)
    current.last = last
    msg = "缺少绘图依赖，正在准备新环境。"
    agent.run_agent_turn.side_effect = [
        json.dumps({"progress": msg, "tools": [{"environment":"new", "reason":"needs plots"}]}),
        json.dumps({"progress": msg, "tools": [{"environment":"new", "reason":"alternate build"}]}),
        _Captured,
    ]
    child = current.job
    child.update = lambda **kw: child.state.update(kw)
    row = dict(policy={"count":1, "internal":False}, runs=[], image="old")
    monkeypatch.setattr(q, "_prepare", lambda *a: current.spec)
    monkeypatch.setattr(agent_run, "Session", lambda *a: current)
    monkeypatch.setattr(q.environments, "candidates", lambda *a: [])
    monkeypatch.setattr(team, "_docker_path", lambda *a: "docker")
    save = Mock()
    monkeypatch.setattr(q, "_save_queue", save)
    def build(*args):
        if args[-1] == "needs plots":
            raise RuntimeError("package version unavailable")
        child.update(image_id="new")
        return "new-tag", None
    monkeypatch.setattr(q, "_new_environment", build)
    with pytest.raises(_Captured):
        q._run_item(child, child, current.plan, SimpleNamespace(
            repository_path=current.repo, report=SimpleNamespace(repo_inspection=None)
        ), None, agent, {"pause":False}, row)
    assert row["image"] == "new" and current.spec.image_tag == "new-tag"
    assert "package version unavailable" in agent.run_agent_turn.call_args_list[1].args[0]
    assert q.public_row(row)["agent_progress"] == msg
    assert save.called


def test_progress_hides_sensitive_data():
    assert "secret" not in agent_run.progress_text("token=secret")
    assert not agent_run.progress_text("请访问 https://example.com")
    assert not agent_run.progress_text("<img src=x>")


@pytest.mark.parametrize(
    "prefix",
    [
        "python",
        "python -u",
        "OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=1 PYTHONHASHSEED=0 python -u",
    ],
)
def test_launch_reaches_runner(tmp_path, monkeypatch, prefix):
    current = session(tmp_path, monkeypatch, Mock())
    current.runner.run = Mock(side_effect=_Captured)
    with pytest.raises(_Captured):
        current.run({"run": f"{prefix} score.py"}, {"internal": False, "count": 1}, 0)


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
    def request(prompt):
        return json.loads(prompt.split(agent_run._INSTRUCTIONS)[1])["request"]
    assert request(once)["mode"] == "once"
    assert request(once)["workbench_runs"] == 1
    assert request(paper)["workbench_runs"] == 10
    assert request(paper)["repeats_in_process"] == 1


def test_new_session_preserves_history(tmp_path, monkeypatch):
    agent = Mock()
    original = session(tmp_path, monkeypatch, agent)
    original.remember({"run": "python score.py"}, "missing training input")
    resumed = session(tmp_path, monkeypatch, agent)
    agent.run_agent_turn.return_value = json.dumps({"stop": "无法获得实验数据。", "evidence": "已核实来源", "barrier": "需要数据持有者许可"})
    with pytest.raises(RuntimeError, match="无法获得实验数据"):
        resumed.measure({}, 0)
    assert "missing training input" in agent.run_agent_turn.call_args.args[0]


def test_stop_is_reviewed_with_protocol_and_evidence(tmp_path, monkeypatch):
    agent = Mock()
    obj = session(tmp_path, monkeypatch, agent)
    obj.context["execution_plan"] = {"steps": [{"goal": "Use the agreed alternate split"}]}
    agent.run_agent_turn.side_effect = [
        json.dumps(dict(stop="Missing split", evidence="No index", barrier="Missing manifest")),
        json.dumps(dict(run="python score.py", deviation="alternate split")),
    ]
    obj.run = Mock(return_value={"value": 1})
    point, recipe = obj.measure({}, 0)
    prompt = agent.run_agent_turn.call_args.args[0]
    assert "Use the agreed alternate split" in prompt and "Missing manifest" in prompt
    assert "禁止伪造分数、改变算法或数据划分" not in prompt
    assert point["value"] == 1 and recipe["deviation"] == "alternate split"


def test_rejected_recipe_is_returned_to_agent(tmp_path, monkeypatch):
    agent = Mock()
    current = session(tmp_path, monkeypatch, agent)
    agent.run_agent_turn.return_value = '{"run":"python score.py"}'
    original = current.run
    def run(action, *args):
        if action["run"] == "python score.py":
            return {"value": 55}
        return original(action, *args)
    current.run = run
    point, recipe = current.measure({}, 0, {"run": "unsupported score.py"})
    assert point["value"] == 55 and recipe["run"] == "python score.py"
    assert "unsupported score.py" in agent.run_agent_turn.call_args.args[0]
    assert "启动程序" in agent.run_agent_turn.call_args.args[0]


def test_final_error_survives_resume_and_long_history(tmp_path, monkeypatch):
    agent = Mock()
    agent.run_agent_turn.side_effect = ['{"run":"badlaunch train.py"}', budget.ExperimentTimeout()]
    current = session(tmp_path, monkeypatch, agent)
    with pytest.raises(budget.ExperimentTimeout):
        current.measure({}, 0)
    for n in range(24):
        current.remember({"read": str(n)}, "x" * 2000)
    resumed = session(tmp_path, monkeypatch, agent)
    assert "badlaunch" in json.dumps(resumed._context({}, 0))
    assert "badlaunch" in resumed._recall({"history": 1})["excerpt"]


def test_agent_can_correct_after_48_failed_turns(tmp_path, monkeypatch):
    agent = Mock()
    agent.run_agent_turn.side_effect = ['{"run":"badlaunch train.py"}'] * 50 + ['{"run":"python train.py"}']
    current = session(tmp_path, monkeypatch, agent)
    original = current.run
    current.run = lambda a, *args: {"value": 5} if a["run"] == "python train.py" else original(a, *args)
    assert current.measure({}, 0)[0]["value"] == 5
    assert agent.run_agent_turn.call_count == 51


def test_mixed_methods_are_retained_without_average():
    row = dict(mixed=True, policy={"count": 2, "aggregate": "mean"},
               runs=[{"measurements": [{"name": "cost", "value": v, "unit": "s"}]} for v in (1, 3)])
    metric, = findings.collect(row, SimpleNamespace(targets=[]))
    assert metric["values"] == [1, 3] and metric["value"] is None


def test_seed_flag_must_be_intentional(tmp_path, monkeypatch):
    current = session(tmp_path, monkeypatch, Mock())
    (current.repo / "unrelated.py").write_text("parser.add_argument('--seed')")
    current.runner.run = Mock(side_effect=_Captured)
    with pytest.raises(_Captured):
        current.run({"run": "python score.py"}, {"count": 3, "internal": False}, 0)
    request = current.runner.run.call_args.kwargs["request"]
    assert json.loads(request.command[-1])[0] == ["score.py"]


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
def test_docker_feedback_and_repeat(tmp_path, monkeypatch):
    from app.studio.provision import windows

    agent = Mock()
    replies = iter(
        [
            {"run": "python score.py"},
            {"run": "NUM=11 python -u score.py", "prepare": "import os;open('parameter','w').write(os.environ['NUM'])"},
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
