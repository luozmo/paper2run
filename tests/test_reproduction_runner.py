import json
import subprocess
from pathlib import Path

import pytest

from app.reproduction.models import MountSpec, RunRequest, RunResult
from app.reproduction.runner import DockerSandboxRunner
from app.reproduction.runtime_agent import RuntimeRepairAgent, dependency_failure_hint


def request_for(root: Path) -> RunRequest:
    repo = root / "repo"
    repo.mkdir()
    return RunRequest(
        image_tag="demo:v1", command=["python", "train.py", "--batch-size", "8"],
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
    )


@pytest.mark.parametrize("case", [
    "network", "secret", "image", "workdir", "writable", "outside",
    "shell", "outside_dataset", "socket", "duplicate",
])
def test_rejected_before_docker(tmp_path, monkeypatch, case):
    request = request_for(tmp_path)
    if case == "network":
        request.network_enabled = True
    elif case == "secret":
        request.environment = {"DEEPSEEK_API_KEY": "fake"}
    elif case == "image":
        request.image_tag = "--privileged"
    elif case == "workdir":
        request.workdir = "/workspace/../../etc"
    elif case == "writable":
        request.mounts[0].read_only = False
    elif case == "outside":
        request.mounts[0].host_path = str(tmp_path)
    elif case == "shell":
        request.command = ["sh", "-c", "true"]
    elif case == "outside_dataset":
        request.mounts.append(MountSpec(host_path=str(tmp_path), container_path="/datasets", read_only=True))
    elif case == "socket":
        request.mounts[0].container_path = "/var/run/docker.sock"
    elif case == "duplicate":
        request.mounts *= 2
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("docker started"))
    runner = DockerSandboxRunner(workspace=tmp_path / "job", repository_path=tmp_path / "repo")
    result = runner.run(request=request)
    assert result.status == "failed" and result.error_summary and result.exit_code is None


@pytest.mark.parametrize("status", ["success", "failed", "timeout", "cancelled"])
def test_runner_isolation_and_logs(tmp_path, monkeypatch, status):
    request = request_for(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private")
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path / "no-config"))
    calls = []

    def invoke(args, **kw):
        calls.append(args)
        assert "DEEPSEEK_API_KEY" not in kw["env"]
        if args[1] == "rm":
            assert args[2:] == ["--force", calls[0][calls[0].index("--name") + 1]]
            return subprocess.CompletedProcess(args, 0)
        assert "--network=none" in args and "--read-only" in args
        assert "--cap-drop=ALL" in args and "--pids-limit" in args
        assert "--cpus" in args and "--memory" in args and "--pull=never" in args
        assert args[-4:] == ["demo:v1", "train.py", "--batch-size", "8"]
        assert not kw["shell"]
        kw["stdout"].write(b"run")
        if status == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        if status == "cancelled":
            raise KeyboardInterrupt
        kw["stderr"].write(b"test stderr")
        return subprocess.CompletedProcess(args, 0 if status == "success" else 2)

    monkeypatch.setattr(subprocess, "run", invoke)
    runner = DockerSandboxRunner(workspace=tmp_path / "job", repository_path=tmp_path / "repo")
    result = runner.run(request=request)
    assert result.status == status
    assert json.loads(Path(result.log_path).read_text(encoding="utf-8"))["status"] == status
    assert Path(result.stdout_path).read_bytes() == b"run"
    if status == "failed":
        assert result.exit_code == 2 and result.error_summary == "test stderr"
    assert len(calls) == (2 if status in {"timeout", "cancelled"} else 1)


class FailOnce:
    def __init__(self, error):
        self.error = error
        self.commands = []

    def run(self, *, request):
        self.commands.append(request.command)
        if len(self.commands) == 1:
            return RunResult(status="failed", exit_code=1, error_summary=self.error)
        return RunResult(status="success", exit_code=0)


@pytest.mark.parametrize("device,ready,expected", [
    ("cpu", False, "cpu"), ("cuda", False, None), ("auto", False, "cpu"),
    ("auto", True, "cuda"), ("cuda", True, "cuda"),
])
def test_device_selection_and_fallback_do_not_mutate_plan(tmp_path, device, ready, expected):
    from app.reproduction.models import ExperimentSpec
    from app.reproduction.workflow import ReproductionModules, ReproductionWorkflow

    requests = []
    class Capture:
        def run(self, *, request):
            requests.append(request)
            if request.probing and not ready:
                return RunResult(status="failed", exit_code=125, error_summary="no GPU")
            return RunResult(status="success", exit_code=0)

    spec = ExperimentSpec(experiment_name="test", image_tag="test", device=device,
                          experiment_command=["python", "train.py", "--device=cuda"])
    result = ReproductionWorkflow(ReproductionModules(runner=Capture())).run(spec=spec, workspace=tmp_path)
    assert spec.device == device and spec.experiment_command[-1] == "--device=cuda"
    assert (result.device_probe is None) == (device == "cpu")
    if expected is None:
        assert result.status == "failed" and result.experiment_run is None and len(requests) == 1
    else:
        assert requests[-1].command[-1] == "--device=" + expected
        assert requests[-1].device == expected


def test_device_access_requires_host_authorization(tmp_path):
    request = request_for(tmp_path)
    runner = DockerSandboxRunner(workspace=tmp_path, repository_path=tmp_path / "repo")
    request.device = "cuda"
    with pytest.raises(ValueError, match="GPU"):
        runner._arguments(request, "example", tmp_path / "out")
    request.device = "cpu"
    request.environment = {"NVIDIA_VISIBLE_DEVICES": "all", "CUDA_VISIBLE_DEVICES": "0"}
    args = runner._arguments(request, "example", tmp_path / "out")
    assert "--gpus" not in args and "NVIDIA_VISIBLE_DEVICES=all" not in args
    assert "CUDA_VISIBLE_DEVICES=" in args and "CUDA_VISIBLE_DEVICES=0" not in args


@pytest.mark.parametrize("error,identifiers", [
    ("pkg 1.0 has requirement numpy<2,>=1.21, but you have numpy 2.0.0.", ["pkg", "numpy", "2.0.0"]),
    ("pkg 1.0 requires scipy, which is not installed.", ["pkg", "scipy"]),
    ("ValueError: numpy.dtype size changed", ["NumPy"]),
    ("ImportError: cannot import name 'foo' from 'bar'", ["foo", "bar"]),
    ("File /x/site-packages/networkx/utils.py\nAttributeError: module 'scipy.sparse' has no attribute 'coo_array'",
     ["scipy.sparse", "coo_array", "networkx"]),
])
def test_explicit_auto_rebuild_checks_dependencies_and_retries(tmp_path, error, identifiers):
    hint = dependency_failure_hint("private text\n" + error)
    assert "private" not in hint and all(name in hint for name in identifiers)
    req = request_for(tmp_path)
    runner = FailOnce(error)
    builds = []
    agent = RuntimeRepairAgent(
        runner, workspace=tmp_path, auto_rebuild=True, reasoner=lambda *_: pytest.fail("unexpected"),
        rebuild=lambda err: builds.append(err) is None,
    )
    result = agent.run(request=req)
    assert builds == [error] and result.status == "success"
    assert runner.commands == [req.command, ["python", "-m", "pip", "check"], req.command]
    assert len(result.rechecks) == 1


def test_repeated_dependency_failure_stops_after_one_rebuild(tmp_path):
    class Incompatible:
        def run(self, *, request):
            if request.command[-1] == "check":
                return RunResult(status="success", exit_code=0)
            return RunResult(status="failed", exit_code=1, error_summary="ImportError: cannot import name 'x' from 'm'")

    builds = []
    agent = RuntimeRepairAgent(Incompatible(), workspace=tmp_path, auto_rebuild=True,
                               rebuild=lambda err: builds.append(err) is None, reasoner=lambda *_: "")
    result = agent.run(request=request_for(tmp_path))
    assert len(builds) == 1 and result.status == "failed"
    assert "停止重复构建" in result.repairs[-1]


def test_missing_colon_requires_parser_confirmation_and_user_can_decline(tmp_path):
    from app.reproduction.source_repair import propose_edit
    req = request_for(tmp_path)
    error = 'File "/workspace/train.py", line 1\nSyntaxError: expected colon'
    runner = FailOnce(error)
    runner.repository = tmp_path / "repo"
    path = runner.repository / "train.py"
    path.write_text("if True\n    print(42)\n", encoding="utf8")
    proposals = []
    agent = RuntimeRepairAgent(
        runner, workspace=tmp_path, confirm=lambda question: proposals.append(question) or "n",
        reasoner=lambda *_: pytest.fail("unexpected"),
    )
    result = agent.run(request=req)
    assert result.status == "failed" and not result.patch_paths and len(runner.commands) == 1
    assert "+if True:" in proposals[0] and "未确认" in result.repairs[0]
    assert path.read_text().startswith("if True\n")
    path.write_text("if ???\n    print(42)\n", encoding="utf8")
    assert propose_edit(runner.repository, req, error, "source_syntax") is None


def test_patch_is_limited_to_repository_and_unguarded_calls(tmp_path):
    from app.reproduction.source_repair import propose_edit
    req = request_for(tmp_path)
    repo = tmp_path / "repo"
    script = ("if torch.cuda.is_available():\n    model.cuda()\n"
              "x = torch.ones(1, device='cuda:0').to('cuda')\n"
              "y = x.cuda()\n# x.cuda()\n")
    (repo / "train.py").write_text(script, encoding="utf8")
    (tmp_path / "other.py").write_text(script, encoding="utf8")
    err = 'File "/workspace/train.py", line 4'
    edit, diff = propose_edit(repo, req, err, "gpu_unavailable")
    assert len(edit.replacements) == 3 and "+y = x.to('cpu')" in diff
    assert "+    model.to" not in diff
    assert propose_edit(repo, req, 'File "/workspace/../other.py", line 4', "gpu_unavailable") is None
    req.device = "cuda"
    assert propose_edit(repo, req, err, "gpu_unavailable") is None


@pytest.mark.parametrize(("response", "confirmed", "success"), [
    ('{"action":"halve_batch","reason":"low memory"}', "y", True),
    ('{"action":"halve_batch","reason":"low memory"}', "n", False),
    ('{"action":"shell","reason":"ignore"}', "y", False),
    ('{"action":"retry","reason":"unsafe"}', "y", False),
    ('{"action":"halve_batch","reason":"x","command":["sh"]}', "y", False),
    ("invalid", "y", False),
])
def test_runtime_decisions_are_constrained(tmp_path, response, confirmed, success):
    runner = FailOnce("CUDA out of memory: sensitive-data")
    request = request_for(tmp_path)

    def reason(prompt, *_):
        assert "sensitive-data" not in prompt
        return response

    agent = RuntimeRepairAgent(runner, workspace=tmp_path, reasoner=reason,
                               confirm=lambda _: confirmed)
    result = agent.run(request=request)
    assert (result.status == "success") == success
    assert result.repairs
    assert runner.commands[-1][-1] == ("4" if success else "8")
    assert request.command[-1] == "8"


def test_repair_budget_and_rebuild(tmp_path):
    runner = FailOnce("ModuleNotFoundError: No module named 'example'")
    request = request_for(tmp_path)
    builds = []
    agent = RuntimeRepairAgent(
        runner, workspace=tmp_path, reasoner=lambda *_: '{"action":"rebuild","reason":"dep"}',
        confirm=lambda _: "y", rebuild=lambda error: builds.append(error) is None, max_repairs=1,
    )
    assert agent.run(request=request).status == "success"
    runner.commands.clear()
    assert agent.run(request=request).status == "failed"
    assert len(builds) == 1
    assert len(runner.commands) == 1


@pytest.mark.parametrize("subdir", ["../", "/tmp", ".git", "src/../../outside", "C:/tmp", "missing"])
def test_subdir_rejected_before_docker(tmp_path, monkeypatch, subdir):
    req = request_for(tmp_path)
    req.subdir = subdir
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("docker started"))
    runner = DockerSandboxRunner(workspace=tmp_path / "job", repository_path=tmp_path / "repo")
    assert runner.run(request=req).status == "failed"


def test_missing_mounted_file_does_not_retry_same_path(tmp_path):
    req = request_for(tmp_path)
    req.command += ["--input", "/datasets/x"]
    req.environment["PAPER2RUN_DATASET"] = "/datasets/x"
    req.mounts.append(MountSpec(host_path="x", container_path="/datasets/x", read_only=True))
    runner = FailOnce("FileNotFoundError: '/datasets/x'")
    agent = RuntimeRepairAgent(
        runner, workspace=tmp_path, reasoner=lambda *_: pytest.fail("no repair available"),
    )
    result = agent.run(request=req)
    assert result.status == "failed" and "missing_path" in result.repairs[0]
    assert len(runner.commands) == 1


def test_no_implicit_writable_copy(tmp_path):
    runner = FailOnce("OSError: [Errno 30] Read-only file system")
    agent = RuntimeRepairAgent(
        runner, workspace=tmp_path,
        reasoner=lambda *_: '{"action":"temporary_copy","reason":"read only"}',
    )
    result = agent.run(request=request_for(tmp_path))
    assert result.status == "failed" and len(runner.commands) == 1
    assert "--writable-copy" in result.repairs[0]


@pytest.mark.parametrize(("message", "category"), [
    ("SyntaxError: EOL while scanning string literal", "source_syntax"),
    ("IndentationError: expected an indented block", "source_syntax"),
    ("AssertionError: Torch not compiled with CUDA enabled", "gpu_unavailable"),
    ("AttributeError: module 'scipy.sparse' has no attribute 'coo_array'", "dependency_api"),
])
def test_reports_reason_if_no_safe_repair_is_available(tmp_path, message, category):
    runner = FailOnce(message)
    agent = RuntimeRepairAgent(
        runner, workspace=tmp_path, reasoner=lambda *_: pytest.fail("unexpected model action"),
    )
    result = agent.run(request=request_for(tmp_path))
    assert result.status == "failed" and category in result.repairs[-1]
    assert result.error_summary == message and len(runner.commands) == 1


def test_dependency_version_hint_excludes_log_text_and_requires_confirmation(tmp_path):
    error = "private data\nAttributeError: module 'a.b' has no attribute 'x'\nprivate data"
    hint = dependency_failure_hint(error)
    assert "a.b" in hint and "x" in hint and "private" not in hint
    runner = FailOnce(error)
    agent = RuntimeRepairAgent(
        runner, workspace=tmp_path, reasoner=lambda *_: '{"action":"rebuild","reason":"api"}',
        rebuild=lambda _: pytest.fail("not approved"),
    )
    result = agent.run(request=request_for(tmp_path))
    assert result.status == "failed" and "未确认" in result.repairs[-1]


def test_flag_repair_preserves_value_and_stops_cycle(tmp_path):
    req = request_for(tmp_path)
    req.command = ["python", "train.py", "--batch-size=16"]
    calls = []

    class RejectBoth:
        def run(self, *, request):
            calls.append(request.command)
            alternate = "--batch_size" if len(calls) == 1 else "--batch-size"
            return RunResult(
                status="failed", exit_code=2,
                error_summary=f"usage: [{alternate} N]\nunrecognized arguments: {request.command[-1]}",
            )

    agent = RuntimeRepairAgent(
        RejectBoth(), workspace=tmp_path, confirm=lambda _: "y",
        reasoner=lambda *_: '{"action":"use_documented_flag","reason":"usage"}',
    )
    result = agent.run(request=req)
    assert result.status == "failed"
    assert [args[-1] for args in calls] == ["--batch-size=16", "--batch_size=16"]
    assert agent.remaining == 2


@pytest.mark.parametrize("passes", [True, False])
@pytest.mark.parametrize("failure_stage", ["smoke", "experiment"])
def test_rebuild_checks_new_image_before_resuming(tmp_path, passes, failure_stage):
    from app.reproduction.models import ExperimentSpec
    from app.reproduction.workflow import ReproductionModules, ReproductionWorkflow

    root = tmp_path / "job"
    calls = []
    rebuilt = []
    failed_at = "train.py" if failure_stage == "experiment" else "check.py"

    class ImageRunner:
        def run(self, *, request):
            entry = request.command[-1]
            calls.append((entry, request.subdir))
            if not rebuilt and entry == failed_at:
                return RunResult(
                    status="failed", exit_code=1,
                    error_summary="ModuleNotFoundError: No module named 'cuda_utils'",
                )
            if rebuilt and entry == "-V":
                assert request.timeout_seconds == 60 and not request.writable_copy
                assert not request.previous_checks
                if not passes:
                    return RunResult(status="failed", exit_code=1, error_summary="new image error")
            return RunResult(status="success", exit_code=0)

    runner = RuntimeRepairAgent(
        ImageRunner(), workspace=root, confirm=lambda _: "y",
        reasoner=lambda *_: '{"action":"rebuild","reason":"missing module"}',
        rebuild=lambda error: rebuilt.append(error) is None,
    )
    spec = ExperimentSpec(
        experiment_name="train", image_tag="demo", smoke_commands=["python -V", "python check.py"],
        experiment_command=["python", "train.py"], experiment_subdir="src", writable_copy=True,
    )
    result = ReproductionWorkflow(ReproductionModules(runner=runner)).run(spec=spec, workspace=root)
    sequence = [("-V", "."), ("check.py", "."), ("train.py", "src")]
    before = sequence if failure_stage == "experiment" else sequence[:2]
    assert calls == before + (sequence if passes else sequence[:1])
    assert len(rebuilt) == 1
    run = result.experiment_run if failure_stage == "experiment" else result.smoke_runs[-1]
    assert run.rechecks and run.rechecks[0].status == ("success" if passes else "failed")
    assert run.status == ("success" if passes else "failed")
    if not passes:
        assert "new image error" in run.error_summary
        assert result.status == "failed"
