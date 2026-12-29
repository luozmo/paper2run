"""Recheck both NDP evaluation protocols on the same five training runs.

Run with the integrated distribution's Python and an existing, trusted NDP trial.
Only the container imports the authors' modules. No API or model calls are needed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import struct
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from uuid import uuid4

from app.reproduction import RunRequest
from app.studio.evaluation import ndp
from app.studio.evaluation.materials import sha256
from app.studio.jobs import JOB_ID, Job, now, save_json
from app.studio.provision.windows import actions, detect, docker_bin
from scripts import run_paper as cli

SEEDS = (0, 1, 2, 3, 4)
EPOCHS = 30
RUN_ID = re.compile(r"paper2run-[0-9a-f]{32}")
PROTOCOL = "Original author training, extra paired evaluation with 10 uniform points"
FIELDS = {"epoch", "default", "ten", "default_indices", "ten_indices"}

# Executed inside the existing offline, resource-limited sandbox. Retain the
# original histories. After each default evaluation, measure a second context
# on the same weights and put all RNG states back before training resumes.
MEASURE = r"""
import json, os, random, runpy, sys
from pathlib import Path
import numpy as np
import torch

seed=int(sys.argv[1])
random.seed(seed)
np.random.seed(seed)
torch.manual_seed(seed)
from models import training as train
original=train.TimeNeuralProcessTrainer.eval_epoch
split=train.cts
rows=[]
def capture(self,loader):
    points=[]
    def probe(x,y,count,extra,**opts):
        result=split(x,y,count,extra,**opts)
        cx=result[0][0,:,0]
        indices=[int(torch.argmin(torch.abs(x[0,:,0]-v)).item()) for v in cx]
        points.append(indices)
        return result
    before=(random.getstate(),np.random.get_state(),torch.get_rng_state())
    saved=self.use_y0
    train.cts=probe
    try:
        default=original(self,loader)
        after=(random.getstate(),np.random.get_state(),torch.get_rng_state())
        random.setstate(before[0])
        np.random.set_state(before[1])
        torch.set_rng_state(before[2])
        self.use_y0=False
        ten=original(self,loader,context_size=10)
        self.epoch_mse_history.pop()
        self.epoch_logp_history.pop()
        random.setstate(after[0])
        np.random.set_state(after[1])
        torch.set_rng_state(after[2])
    finally:
        self.use_y0=saved
        train.cts=split
    assert len(points)==2 and len(points[1])==10
    rows.append(dict(epoch=len(rows)+1,default=default[0],ten=ten[0],
                     default_indices=points[0],ten_indices=points[1]))
    print("paired",len(rows),default[0],ten[0],flush=True)
    return default
train.TimeNeuralProcessTrainer.eval_epoch=capture
sys.argv=["main.1d_regression","--model","ndp","--data","sine",
          "--exp_name","paper2run_seed_"+str(seed),"--epochs","30"]
runpy.run_module("main.1d_regression",run_name="__main__")
assert len(rows)==30
Path("results/paired.json").write_text(json.dumps(dict(seed=seed,epochs=rows),
    allow_nan=False),encoding="utf-8")
"""


def summary(numbers):
    if len(numbers) != len(SEEDS) or not all(
        math.isfinite(x) and x >= 0 for x in numbers
    ):
        raise ValueError("Incomplete or invalid series")
    mean = statistics.mean(numbers)
    return {
        "mean": mean,
        "sem": statistics.stdev(numbers) / math.sqrt(len(numbers)),
        "difference": mean - ndp.CASE.target,
        "relative": (mean - ndp.CASE.target) / ndp.CASE.target,
    }


def _local(path):
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("任务或结果路径含有重定向。")
    return path


def _read(path):
    from app.studio.evaluation.ndp_report import read_json

    return read_json(path)


def _same(a, b):
    # Equality alone would accept JSON booleans in place of 0 and 1.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(
        b, sort_keys=True, allow_nan=False
    )


def _save(path, data):
    # jobs.save_json replaces from a fixed .tmp file. Never follow a stale link.
    temp = _local(path.with_suffix(".tmp"))
    if temp.exists() and temp.stat().st_nlink != 1:
        raise ValueError("临时文件路径异常。")
    save_json(_local(path), data)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _run_output(workspace, run, command):
    if (
        run.get("status") != "success"
        or type(run.get("exit_code")) is not int
        or run["exit_code"] != 0
        or run.get("command") != command
        or run.get("device") != "cpu"
        or run.get("writable_copy") is not True
        or run.get("subdir", ".") != "."
        or run.get("pipeline") is not None
        or run.get("patch_paths")
        or run.get("repairs")
        or not _number(run.get("duration_seconds"))
    ):
        raise ValueError("无法确认原命令已在 CPU 临时副本中成功运行。")
    out = Path(run.get("output_dir") or ".")
    directory = out.parent
    if (
        directory.parent != workspace / "reproduction" / "runs"
        or not RUN_ID.fullmatch(directory.name)
        or out.name != "outputs"
        or not _local(out).is_dir()
    ):
        raise ValueError("运行结果目录与本次任务不匹配。")
    for key, filename in (
        ("stdout_path", "stdout.log"),
        ("stderr_path", "stderr.log"),
        ("log_path", "run.json"),
    ):
        path = directory / filename
        if run.get(key) != str(path) or not _local(path).is_file():
            raise ValueError("运行记录路径与本次任务不匹配。")
    if not _same(_read(directory / "run.json"), run):
        raise ValueError("运行记录与执行器原始结果不一致。")
    return out


def _inputs(job_dir):
    from app.studio.evaluation.series_evidence import verify_trial

    state = _read(job_dir / "state.json")
    trial = verify_trial(Job(job_dir, state))
    repo = job_dir / "repositories" / state["folder"]
    return repo, trial["tag"], trial["image"]


def _command(seed):
    return ["python", "-c", MEASURE, str(seed)]


def _paired_lines(path):
    # Read only complete lines. During a live run the last line may be partial.
    with _local(path).open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n") or not line.startswith(b"paired "):
                continue
            try:
                _, epoch, default, ten = line.split()
                epoch, default, ten = int(epoch), float(default), float(ten)
            except ValueError:
                continue
            if 1 <= epoch <= EPOCHS and _number(default) and _number(ten):
                yield epoch, default, ten


def validate(root, run, seed):
    from app.studio.evaluation.ndp_report import check_stdout, read_array

    if type(seed) is not int or seed not in SEEDS:
        raise ValueError("随机种子超出评测范围。")
    directory = root / f"seed-{seed}"
    if not _same(run, _read(directory / "result.json")):
        raise ValueError("种子结果与实验记录不一致。")
    out = _run_output(directory, run, _command(seed))
    (paired,) = out.glob("*-paired.json")
    (mse,) = out.glob("*-test_mse_history.npy")
    if not re.fullmatch(r"copy-\d{3}-paired\.json", paired.name) or not re.fullmatch(
        r"copy-\d{3}-test_mse_history\.npy", mse.name
    ):
        raise ValueError("实验原始结果文件名不一致。")
    values, _ = read_array(mse, EPOCHS)
    result = _read(paired)
    rows = result["epochs"]
    if (
        set(result) != {"seed", "epochs"}
        or type(result["seed"]) is not int
        or result["seed"] != seed
        or not isinstance(rows, list)
        or len(rows) != EPOCHS
    ):
        raise ValueError("随机种子或训练轮数与协议不一致。")
    stdout = out.parent / "stdout.log"
    for index, (v, row) in enumerate(zip(values, rows), 1):
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise ValueError("逐轮记录与协议不一致。")
        a, b = row["default_indices"], row["ten_indices"]
        if not (
            type(row["epoch"]) is int
            and row["epoch"] == index
            and _number(row["default"])
            and row["default"] == v
            and _number(row["ten"])
            and isinstance(a, list)
            and isinstance(b, list)
            and 1 <= len(a) <= 10
            and a[0] == 0
            and all(type(k) is int and 0 <= k < 100 for k in a + b)
            and len(set(a)) == len(a)
            and len(b) == len(set(b)) == 10
        ):
            raise ValueError(f"种子 {seed} 第 {index} 轮证据不一致。")
    check_stdout(out.parent, run["duration_seconds"], rows)
    files = (
        directory / "result.json",
        out.parent / "run.json",
        stdout,
        out.parent / "stderr.log",
        paired,
        mse,
    )
    return {
        "seed": seed,
        "seconds": run["duration_seconds"],
        "paired": str(paired.relative_to(root)),
        "default_array": str(mse.relative_to(root)),
        **rows[-1],
        "evidence_sha256": {p.name: sha256(_local(p)) for p in files},
    }


def _resume(output, protocol):
    from app.studio.evaluation.ndp_report import _timestamp

    if _local(output / "summary.json").exists():
        raise FileExistsError("批次已经完成，请新建输出目录。")
    meta = _read(output / "manifest.json")
    if (
        any(not _same(meta.get(k), v) for k, v in protocol.items())
        or not _same(meta.get("evidence_version", 1), 1)
        or not isinstance(meta.get("started"), str)
        or not isinstance(meta.get("rows"), list)
        or set(meta) - protocol.keys() - {"rows", "started", "evidence_version"}
    ):
        raise ValueError("批次任务、镜像或评测协议不一致。")
    _timestamp(meta["started"])
    saved = {}
    for row in meta["rows"]:
        seed = row["seed"]
        if type(seed) is not int or seed not in SEEDS or seed in saved:
            raise ValueError("种子重复或超出评测范围。")
        saved[seed] = row
    checked = []
    for seed in SEEDS:
        path = _local(output / f"seed-{seed}" / "result.json")
        if seed not in saved and not path.exists():
            continue
        run = _read(path)
        if seed not in saved and run.get("status") in {
            "failed",
            "timeout",
            "cancelled",
        }:
            continue
        # A crash may leave a successful result before the manifest swap.
        row = validate(output, run, seed)
        if seed in saved:
            original = saved[seed]
            if "evidence_sha256" not in original and "evidence_version" not in meta:
                original = dict(original, evidence_sha256=row["evidence_sha256"])
            if not _same(original, row):
                raise ValueError(f"种子 {seed} 的汇总或原始文件已变化。")
        checked.append(row)
    return dict(protocol, started=meta["started"], rows=checked, evidence_version=1)


@contextmanager
def _exclusive(job_id):
    # OS releases the lock on a crash. Do not put lock files in the trial.
    path = Path(tempfile.gettempdir()) / f"paper2run-ndp-{job_id}.lock"
    with _local(path).open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("该任务已有评测运行中。") from exc
        yield


def _image(engine, tag):
    cli_path = Path(engine)
    external, _ = detect._context(cli_path)
    item = detect.Inventory(windows=os.name == "nt", cli=cli_path, external=external)
    if external or not actions.local_endpoint(item):
        raise ValueError("正式评测只使用本机 Docker，请检查当前连接。")
    try:
        image = subprocess.check_output(
            [engine, "image", "inspect", tag, "--format", "{{.Id}}"],
            text=True,
            timeout=20,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        if actions.check(item, lambda _: None) != "ready":
            raise ValueError(
                "本机运行环境没有就绪。请到设置中检查连接后继续。"
            ) from exc
        raise ValueError(
            "无法读取原试跑镜像。请从原论文重新试跑，再开始新实验。"
        ) from exc
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("无法确认本地试跑镜像的 ID。")
    return image


def _emit(progress, seed, completed, epoch, message, **values):
    if progress is not None:
        progress(
            dict(seed=seed, completed=completed, epoch=epoch, message=message, **values)
        )
    else:
        metrics = f" default={values['default']} ten={values['ten']}" if values else ""
        print(f"{now()} seed={seed} {message}{metrics}", flush=True)


def _verified(progress, row, completed):
    seed = row["seed"]
    _emit(
        progress,
        seed,
        completed,
        EPOCHS,
        f"种子 {seed} 的 {EPOCHS} 轮结果已核实。",
        default=row["default"],
        ten=row["ten"],
        seconds=row["seconds"],
    )


def _run(runner, request, directory, seed, completed, progress):
    # Leave runner.run on the caller thread for its own timeout/Ctrl+C cleanup.
    runs = _local(directory / "reproduction" / "runs")
    previous = set(runs.glob("paper2run-*"))
    if progress is None:
        return runner.run(request=request)
    done = Event()

    def follow():
        last = 0
        while True:
            finished = done.wait(0.5)
            try:
                current = set(runs.glob("paper2run-*")) - previous
                if len(current) == 1:
                    log = current.pop() / "stdout.log"
                    if RUN_ID.fullmatch(log.parent.name) and log.is_file():
                        for epoch, default, ten in _paired_lines(log):
                            if epoch == last + 1:
                                last = epoch
                                _emit(
                                    progress,
                                    seed,
                                    completed,
                                    epoch,
                                    f"种子 {seed} 已评估第 {epoch} 轮。",
                                    default=default,
                                    ten=ten,
                                )
            except OSError:
                pass  # A live file may not be readable until the runner closes it.
            if finished:
                return

    with ThreadPoolExecutor(max_workers=1) as pool:
        follower = pool.submit(follow)
        try:
            result = runner.run(request=request)
        finally:
            done.set()
        follower.result()
        return result


def execute(
    job_dir: Path,
    output: Path,
    *,
    progress=None,
    should_pause=None,
    resume=False,
    expected_image: str = "",
) -> str:
    """Run only missing seeds, pausing between validated runs."""
    job_dir = _local(Path(job_dir).absolute())
    output = _local(Path(output).absolute())
    if not JOB_ID.fullmatch(job_dir.name):
        raise ValueError("任务编号无效。")
    with _exclusive(job_dir.name):
        repo, tag, image = _inputs(job_dir)
        if output.is_relative_to(repo):
            raise ValueError("请将结果保存到示例仓库之外。")
        engine = docker_bin()
        if not engine or not hasattr(cli, "DockerSandboxRunner"):
            raise RuntimeError("正式评测需要整合版 Docker 执行器。")
        if (
            tag != cli._build_image_tag(job_dir.name)
            or _image(engine, tag) != image
            or (expected_image and image != expected_image)
        ):
            raise ValueError("本地镜像与单轮试跑记录不一致。")
        protocol = {
            "image": image,
            "tag": tag,
            "seeds": list(SEEDS),
            "epochs": EPOCHS,
            "paper": ndp.CASE.paper_url,
            "commit": ndp.CASE.commit,
            "job": job_dir.name,
            "protocol": PROTOCOL,
            "instrumentation_sha256": hashlib.sha256(MEASURE.encode()).hexdigest(),
        }
        if resume:
            meta = _resume(output, protocol)
        else:
            output.mkdir(parents=True, exist_ok=False)
            meta = dict(protocol, started=now(), rows=[], evidence_version=1)
        manifest = output / "manifest.json"
        _save(manifest, meta)
        if progress is not None:
            for row in meta["rows"]:
                _verified(progress, row, len(meta["rows"]))
        for seed in SEEDS:
            if any(row["seed"] == seed for row in meta["rows"]):
                continue
            completed = len(meta["rows"])
            if should_pause is not None and should_pause():
                _emit(
                    progress, seed, completed, 0, f"已暂停，下一次从种子 {seed} 开始。"
                )
                return "paused"
            if _inputs(job_dir) != (repo, tag, image) or _image(engine, tag) != image:
                raise ValueError("示例目录或试跑镜像发生变化，评测已停止。")
            directory = _local(output / f"seed-{seed}")
            directory.mkdir(exist_ok=resume)
            result = _local(directory / "result.json")
            if result.exists():
                # Older batches put unsuccessful attempts in the canonical slot.
                if _read(result).get("status") not in {
                    "failed",
                    "timeout",
                    "cancelled",
                }:
                    raise FileExistsError("已有种子记录，无法覆盖。")
                result.rename(directory / f"failed-{uuid4().hex}.json")
            runner = cli.DockerSandboxRunner(
                workspace=directory,
                repository_path=repo,
                docker_bin=engine,
                allow_gpu=False,
            )
            request = RunRequest(
                image_tag=image,
                workdir="/work",
                writable_copy=True,
                command=_command(seed),
                network_enabled=False,
                mounts=[
                    {
                        "host_path": str(repo),
                        "container_path": "/work",
                        "read_only": True,
                    }
                ],
                environment={"PYTHONHASHSEED": str(seed)},
                timeout_seconds=1800,
            )
            _emit(progress, seed, completed, 0, f"正在训练种子 {seed}。")
            run = _run(runner, request, directory, seed, completed, progress)
            raw = run.model_dump(mode="json")
            if run.status != "success" or run.exit_code != 0:
                _save(directory / f"failed-{uuid4().hex}.json", raw)
                raise RuntimeError(f"种子 {seed} 执行失败，已保留本次运行记录。")
            _save(result, raw)
            try:
                row = validate(output, raw, seed)
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                IndexError,
                SyntaxError,
                struct.error,
                OverflowError,
                RecursionError,
            ) as exc:
                # A zero exit code alone does not make this a checkpoint.
                result.rename(directory / f"failed-{uuid4().hex}.json")
                raise ValueError(
                    f"种子 {seed} 的原始结果未通过复核，已保留本次运行记录。"
                ) from exc
            meta["rows"].append(row)
            meta["rows"].sort(key=lambda item: item["seed"])
            _save(manifest, meta)
            _verified(progress, row, completed + 1)
        meta = _resume(output, protocol)
        meta["completed"] = now()
        for key in ("default", "ten"):
            meta[key] = summary([r[key] for r in meta["rows"]])
        _save(output / "summary.json", meta)
        if progress is None:
            print(json.dumps({k: meta[k] for k in ("default", "ten")}), flush=True)
        return "completed"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--resume", action="store_true", help="复核未完成批次并继续")
    args = parser.parse_args()
    execute(args.job_dir, args.output, resume=args.resume)
