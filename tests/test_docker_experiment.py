"""Opt-in Linux container tests. Use only a local official Python image."""

import os
import subprocess
from pathlib import Path

import pytest

from app.reproduction.dataset import DefaultDatasetProvider
from app.reproduction.models import DatasetRequest, ExperimentSpec, MountSpec, PipelineSteps, RunRequest
from app.reproduction.runner import DockerSandboxRunner
from app.reproduction.runtime_agent import RuntimeRepairAgent
from app.reproduction.workflow import ReproductionModules, ReproductionWorkflow

pytestmark = pytest.mark.skipif(
    os.getenv("PAPER2RUN_TEST_DOCKER") != "1", reason="requires local python:3.11-slim",
)


def _local_case(tmp_path):
    repo = tmp_path / "original"
    repo.mkdir()
    spec = ExperimentSpec(
        experiment_name="sample", image_tag="python:3.11-slim",
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
        experiment_command=["python", "train.py"],
    )
    return repo, spec


@pytest.mark.parametrize("fail", [True, False])
def test_stages_share_files_and_stop_on_first_failure(tmp_path, fail):
    repo, spec = _local_case(tmp_path)
    (repo / "prepare.py").write_text("open('data.txt', 'w').write('prepared')", encoding="utf8")
    (repo / "train.py").write_text(
        "import sys\nassert open('data.txt').read() == 'prepared'\n"
        "open(sys.argv[2], 'w').write('trained')\n"
        + ("sys.exit(7)" if fail else ""), encoding="utf8",
    )
    (repo / "evaluate.py").write_text(
        "assert open('weights.txt').read() == 'trained'\n"
        "open('/outputs/done', 'w').write('evaluated')", encoding="utf8",
    )
    spec.pipeline = PipelineSteps(before=[["python", "prepare.py"]], after=[["python", "evaluate.py"]])
    spec.experiment_command.extend(["--output", "weights.txt"])
    workflow = ReproductionWorkflow(ReproductionModules(
        runner=DockerSandboxRunner(workspace=tmp_path, repository_path=repo),
    ))
    run = workflow.run(spec=spec, workspace=tmp_path).experiment_run
    assert run.exit_code == (7 if fail else 0), run
    assert run.failed_step == (2 if fail else None)
    assert (Path(run.output_dir) / "done").exists() == (not fail)
    assert any(Path(run.output_dir).glob("copy-*-weights.txt"))
    assert not (repo / "data.txt").exists() and not (repo / "weights.txt").exists()


def test_source_change_invalidates_pending_patch(tmp_path):
    from app.reproduction.source_repair import propose_edit

    repo, spec = _local_case(tmp_path)
    script = repo / "train.py"
    script.write_text('"""bad""""\n', encoding="utf8")
    req = RunRequest(image_tag=spec.image_tag, command=spec.experiment_command,
                     mounts=spec.mounts, writable_copy=True)
    edit, _ = propose_edit(repo, req, 'File "/workspace/train.py", line 1', "source_syntax")
    req.patches = [edit]
    script.write_text("print('changed')\n", encoding="utf8")
    run = DockerSandboxRunner(workspace=tmp_path, repository_path=repo).run(request=req)
    assert run.status == "failed" and "Source changed after diagnosis" in run.error_summary
    assert not Path(run.stdout_path).read_text()


def test_patch_survives_smoke_then_repairs_cpu_inside_copy(tmp_path):
    repo, spec = _local_case(tmp_path)
    original = '"""description""""\nvalue = 9\n'
    (repo / "params.py").write_text(original, encoding="utf8")
    script = """from params import value
class Tensor:
    def cuda(self):
        raise RuntimeError('CUDA not available')
    def to(self, device):
        assert device == 'cpu'
        return value
assert Tensor().cuda() == 9
"""
    (repo / "train.py").write_text(script, encoding="utf8")
    spec.smoke_commands = ['python -c "import params"']
    agent = RuntimeRepairAgent(
        DockerSandboxRunner(workspace=tmp_path, repository_path=repo), workspace=tmp_path,
        auto_repair=True, reasoner=lambda *_: pytest.fail("unexpected model call"),
    )
    result = ReproductionWorkflow(ReproductionModules(runner=agent)).run(spec=spec, workspace=tmp_path)
    assert result.smoke_runs[0].status == "success", result.smoke_runs
    assert result.experiment_run.status == "success", result.experiment_run
    assert len(result.experiment_run.patch_paths) == 2
    assert all(Path(path).is_file() for path in result.experiment_run.patch_paths)
    assert (repo / "params.py").read_text(encoding="utf8") == original
    assert (repo / "train.py").read_text(encoding="utf8") == script


@pytest.mark.skipif(os.getenv("PAPER2RUN_TEST_GPU") != "1", reason="requires NVIDIA GPU")
def test_single_gpu_offline_driver_and_memory(tmp_path):
    repo, spec = _local_case(tmp_path)
    spec.device = "cuda"
    (repo / "train.py").write_text("""import ctypes as c
import os
assert os.getuid() != 0
driver = c.CDLL('libcuda.so.1')
assert driver.cuInit(0) == 0
n = c.c_int()
assert driver.cuDeviceGetCount(c.byref(n)) == 0 and n.value == 1
ctx = c.c_void_p()
assert driver.cuDevicePrimaryCtxRetain(c.byref(ctx), 0) == 0
assert driver.cuCtxSetCurrent(ctx) == 0
mem = c.c_uint64()
assert driver.cuMemAlloc_v2(c.byref(mem), c.c_size_t(4)) == 0
assert driver.cuMemsetD32_v2(mem, 42, c.c_size_t(1)) == 0
x = c.c_int()
assert driver.cuMemcpyDtoH_v2(c.byref(x), mem, c.c_size_t(4)) == 0
assert x.value == 42
assert driver.cuMemFree_v2(mem) == 0
""", encoding="utf8")
    workflow = ReproductionWorkflow(ReproductionModules(
        runner=DockerSandboxRunner(workspace=tmp_path, repository_path=repo, allow_gpu=True),
    ))
    result = workflow.run(spec=spec, workspace=tmp_path)
    assert result.device_probe.status == "success", result.device_probe
    assert result.experiment_run.exit_code == 0, result.experiment_run
    assert result.experiment_run.device == "cuda"


def test_minimal_experiment(tmp_path: Path) -> None:
    repo = tmp_path / "repository"
    repo.mkdir()
    (repo / "train.py").write_text(
        """import os, sys
from pathlib import Path
assert os.getuid() != 0
assert not os.access('train.py', os.W_OK)
data = Path(sys.argv[2])
assert str(data) == os.environ['PAPER2RUN_DATASET']
assert not os.access(data, os.W_OK)
xs = list(map(float, data.read_text().split()))
mean = sum(xs)/len(xs)
print('mean:', mean)
Path('/outputs/mean.txt').write_text(str(mean))
""", encoding="utf-8")
    workspace = tmp_path / "workspace"
    (workspace / "dataset").mkdir(parents=True)
    (workspace / "dataset/tiny.txt").write_text("1 2 3", encoding="utf-8")
    spec = ExperimentSpec(
        experiment_name="mean", image_tag="python:3.11-slim",
        dataset_request=DatasetRequest(name="tiny", target_relative_path="dataset/tiny.txt"),
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
        smoke_commands=["python -V"],
        experiment_command=["python", "train.py", "--data-path", "tiny.txt"],
    )
    workflow = ReproductionWorkflow(ReproductionModules(
        runner=DockerSandboxRunner(workspace=workspace, repository_path=repo),
        dataset=DefaultDatasetProvider(),
    ))
    result = workflow.run(spec=spec, workspace=workspace)
    assert [s.status for s in result.stages[:3]] == ["completed"] * 3, result
    assert result.status == "incomplete"  # No metric evaluator installed.
    run = result.experiment_run
    assert run and run.exit_code == 0
    assert "mean: 2.0" in Path(run.stdout_path).read_text()
    assert (Path(run.output_dir) / "mean.txt").read_text() == "2.0"


def test_write_retry_keeps_original_repository_unchanged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "settings.txt"
    source.write_text("original", encoding="utf-8")
    (repo / "train.py").write_text(
        "from pathlib import Path\n"
        "Path('settings.txt').write_text('temporary')\n"
        "Path('/outputs/proof').write_text(Path('settings.txt').read_text())\n",
        encoding="utf-8",
    )
    root = tmp_path / "workspace"
    agent = RuntimeRepairAgent(
        DockerSandboxRunner(workspace=root, repository_path=repo),
        workspace=root, confirm=lambda _: "y",
        reasoner=lambda *_: '{"action":"temporary_copy","reason":"read-only input"}',
    )
    result = agent.run(request=RunRequest(
        image_tag="python:3.11-slim", command=["python", "train.py"],
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
    ))
    assert result.status == "success" and result.writable_copy, result
    assert len(result.repairs) == 1
    assert (Path(result.output_dir) / "proof").read_text() == "temporary"
    assert source.read_text() == "original"


def test_real_timeout_removes_container(tmp_path: Path) -> None:
    repo = tmp_path / "repository"
    repo.mkdir()
    runner = DockerSandboxRunner(workspace=tmp_path / "workspace", repository_path=repo)
    result = runner.run(request=RunRequest(
        image_tag="python:3.11-slim", command=["python", "-c", "import time;time.sleep(60)"],
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
        timeout_seconds=3,
    ))
    assert result.status == "timeout", result
    name = Path(result.log_path).parent.name
    assert not subprocess.check_output([
        runner.docker, "ps", "-aq", "--filter", "name=" + name,
    ]).strip()


def test_copy_exports_new_and_changed_files_but_not_old_or_symlinks(tmp_path):
    repo = tmp_path / "repo"
    (repo / "output/fold").mkdir(parents=True)
    (repo / "output/fold/result.csv").write_bytes(b"old")
    (repo / "output/unchanged.csv").write_bytes(b"unchanged")
    (repo / "train.py").write_text(
        """import os
from pathlib import Path
p = Path('output/fold/result.csv')
ts = p.stat().st_mtime_ns
p.write_bytes(b'new')
os.utime(p, ns=(ts, ts))
Path('output/link').symlink_to('fold', target_is_directory=True)
Path('output/same').symlink_to('fold/result.csv')
Path('log').mkdir()
Path('log/run.json').write_bytes(b'{}')
""", encoding="utf-8",
    )
    runner = DockerSandboxRunner(workspace=tmp_path / "work", repository_path=repo)
    result = runner.run(request=RunRequest(
        image_tag="python:3.11-slim", command=["python", "train.py"], writable_copy=True,
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
    ))
    assert result.status == "success", result
    assert sorted(p.read_bytes() for p in Path(result.output_dir).iterdir()) == [b"new", b"{}"]
    assert (repo / "output/fold/result.csv").read_bytes() == b"old"
    assert not (repo / "log").exists()


def test_nested_entry_repair_keeps_smoke_at_root_and_exports_new_files(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "results").mkdir()
    (repo / "results/old.txt").write_text("old")
    (repo / "src/main.py").write_text(
        """from pathlib import Path
assert Path.cwd().name == 'src'
Path('../results/run:01.txt').write_text('new')
Path('../results/link').symlink_to('../src/main.py')
""", encoding="utf-8",
    )
    work = tmp_path / "job"
    spec = ExperimentSpec(
        experiment_name="nested", image_tag="python:3.11-slim",
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
        smoke_commands=["python -c \"import os; assert os.getcwd() == '/workspace'\""],
        experiment_command=["python", "main.py"], experiment_subdir="src",
    )
    runner = RuntimeRepairAgent(
        DockerSandboxRunner(workspace=work, repository_path=repo),
        workspace=work, confirm=lambda _: "y",
        reasoner=lambda *_: '{"action":"temporary_copy","reason":"read only"}',
    )
    workflow = ReproductionWorkflow(ReproductionModules(runner=runner))
    result = workflow.run(spec=spec, workspace=work)
    assert result.smoke_runs[0].status == "success"
    run = result.experiment_run
    assert run and run.status == "success" and run.subdir == "src", result
    assert run.writable_copy and len(run.repairs) == 1
    files = list(Path(run.output_dir).iterdir())
    assert len(files) == 1 and files[0].name.endswith("run_01.txt")
    assert files[0].read_text() == "new"
    assert list((repo / "results").iterdir()) == [repo / "results/old.txt"]


def test_multiline_minimal_run_and_bounded_logs(tmp_path):
    from app.repo_inspection import RepositoryInspector
    from app.reproduction.models import EnvironmentPlan, ReproductionPlan
    from app.reproduction.spec_builder import DefaultExperimentSpecBuilder
    from scripts.run_paper import _review_command

    repo = tmp_path / "repository"
    (repo / "src").mkdir(parents=True)
    (repo / "README.md").write_text(
        "cd src\npython -u train.py \\\n  --max-epochs 90 \\\n  --config ../tiny.json\n",
        encoding="utf-8",
    )
    (repo / "tiny.json").write_text('{"name":"demo"}', encoding="utf-8")
    (repo / "src/train.py").write_text(
        """import argparse, sys, json
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument('--max-epochs', type=int)
p.add_argument('--config')
args = p.parse_args()
assert json.loads(Path(args.config).read_text())['name'] == 'demo'
for epoch in range(args.max_epochs):
    Path('/outputs/epoch-{}'.format(epoch)).touch()
for stream in (sys.stdout, sys.stderr):
    print('start', 'x' * 200000, 'end', file=stream)
""", encoding="utf-8",
    )
    work = tmp_path / "job"
    plan = ReproductionPlan(
        paper_title="Demo", repository_url="https://github.com/example/demo",
        repository_status="likely_official", experiment_name="training", selection_reason="tiny",
        metric={"name": "demo", "paper_value_text": "1", "paper_value": 1,
                "evidence": [{"quote": "1", "locator": "Table 1"}]},
        tolerance_relative=0.01, tolerance_reason="demo", success_definition="demo",
        steps=[{"id": "one", "goal": "train"}],
    )
    inspection = RepositoryInspector().inspect(repository_path=repo, repo_url=plan.repository_url)
    workflow = ReproductionWorkflow(ReproductionModules(
        spec_builder=DefaultExperimentSpecBuilder(),
        runner=DockerSandboxRunner(workspace=work, repository_path=repo, log_limit_bytes=4096),
    ))
    spec = workflow.build_experiment_spec(
        reproduction_plan=plan, repository_inspection=inspection,
        environment_plan=EnvironmentPlan(
            base_image="python:3.11-slim", workdir="/workspace",
            build_context=".", smoke_commands=["python -V"],
        ),
        image_tag="python:3.11-slim", repository_path=repo,
    )
    _review_command(spec, minimal=True, confirm=None, agent=None, workspace=work)
    result = workflow.run(spec=spec, workspace=work)
    run = result.experiment_run
    assert run and run.status == "success", result
    assert [p.name for p in Path(run.output_dir).iterdir()] == ["epoch-0"]
    for path in (run.stdout_path, run.stderr_path):
        data = Path(path).read_bytes()
        assert len(data) == 4096 and b"log truncated" in data
        assert data.startswith(b"start") and data.rstrip().endswith(b"end")


def test_large_stderr_keeps_final_exception(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    runner = DockerSandboxRunner(workspace=tmp_path / "job", repository_path=repo, log_limit_bytes=4096)
    run = runner.run(request=RunRequest(
        image_tag="python:3.11-slim",
        command=["python", "-c", "import sys; print('x'*200000,file=sys.stderr); raise RuntimeError('last error')"],
        mounts=[MountSpec(host_path=str(repo), container_path="/workspace", read_only=True)],
    ))
    assert run.status == "failed" and run.exit_code == 1
    assert run.error_summary.endswith("RuntimeError: last error")
    assert Path(run.stderr_path).stat().st_size == 4096
