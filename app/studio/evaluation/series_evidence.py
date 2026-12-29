"""Link completed NDP runs to their original Studio trial and publish offline evidence."""

from __future__ import annotations

import re
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from app.studio.evaluation import ndp, ndp_trial
from app.studio.evaluation import ndp_report, ndp_series
from app.studio.evaluation.ndp_report import read_file, read_json
from app.studio.jobs import JOB_ID, Job
from scripts import run_paper as cli

_BAD_RECORD = (
    OSError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    OverflowError,
    SyntaxError,
    struct.error,
    RecursionError,
)


def _built_image(workspace: Path, tag: str) -> str:
    env = workspace / "environment"
    build = read_json(env / "build_result.json")
    if (
        build["status"] != "success"
        or type(build["exit_code"]) is not int
        or build["exit_code"] != 0
        or build["image_tag"] != tag
        or build["log_path"] != "build.log"
        or read_file(env / "Dockerfile").decode().replace("\r\n", "\n")
        != ndp_trial.dockerfile()
    ):
        raise ValueError("单轮试跑的构建结果与指定环境不匹配。")
    # BuildKit with the containerd image store reports a manifest list. The
    # classic store records the image ID on a 'writing image' line instead.
    log = read_file(env / "build.log").decode("utf8")
    images = set(
        re.findall(
            r"(?m)^(?:#\d+ )?(?:exporting manifest list|writing image) "
            r"(sha256:[0-9a-f]{64})(?:\s|$)",
            log,
        )
    )
    if len(images) != 1 or not re.search(
        rf"(?m)^(?:#\d+ )?naming to (?:docker.io/library/)?{re.escape(tag)}(?:\s|$)",
        log,
    ):
        raise ValueError("无法从单轮试跑构建日志确认镜像编号与标签。")
    return images.pop()


def _trial(job: Job, files: dict) -> dict:
    state = job.state
    root = job.directory
    workspace = job.workspace
    folder = state["folder"]
    if (
        not JOB_ID.fullmatch(root.name)
        or state["id"] != root.name
        or state["trial"] is not True
        or state["status"] != "finished"
        or not ndp_trial.eligible(state)
        or workspace != root / "workspace"
        or not folder
        or Path(folder).name != folder
        or folder == ".."
    ):
        raise ValueError("请选择已完成单轮试跑的 NDP 示例任务。")
    saved = read_json(root / "state.json")
    keys = (
        "id",
        "trial",
        "sample",
        "source",
        "status",
        "folder",
        "commit",
        "repository",
        "result",
        "ndp_check",
    )
    if any(not ndp_series._same(saved[k], state[k]) for k in keys):
        raise ValueError("磁盘上的单轮试跑与当前任务不一致。")
    repo = root / "repositories" / folder
    materials = root.parents[1] / "evaluation"
    for path in (repo, root / "paper.pdf", ndp.CASE.archive(materials)):
        if path.resolve(strict=True) != path.absolute():
            raise ValueError("单轮试跑输入路径含有重定向。")
    ndp_trial.verify_inputs(job, materials, repo)
    tag = cli._build_image_tag(root.name)
    spec = read_json(workspace / "planning" / "spec.json")
    command = list(ndp_trial.COMMAND)
    if (
        spec["image_tag"] != tag
        or spec["experiment_command"] != command
        or spec["device"] != "cpu"
        or spec["workdir"] != "/work"
        or spec["writable_copy"] is not True
        or spec["experiment_subdir"] != "."
        or spec["pipeline"] is not None
        or spec["environment"] != {}
        or spec["mounts"]
        != [{"host_path": str(repo), "container_path": "/work", "read_only": True}]
        or spec["mounts"][0]["read_only"] is not True
    ):
        raise ValueError("原试跑的镜像标签、命令或挂载仓库不匹配。")
    reproduction = workspace / "reproduction"
    result = read_json(reproduction / "result.json")
    check = read_json(reproduction / "ndp-check.json")
    if (
        not ndp_series._same(result, state["result"])
        or not ndp_series._same(check, state["ndp_check"])
        or [s["status"] for s in result["stages"] if s["stage"] == "experiment"]
        != ["completed"]
    ):
        raise ValueError("单轮试跑结果与任务记录不符。")
    run = result["experiment_run"]
    out = ndp_series._run_output(workspace, run, command)
    (array,) = out.glob("*test_mse_history.npy")
    values, raw = ndp_report.read_array(array, 1)
    if (
        not re.fullmatch(r"copy-[0-9]{3}-test_mse_history\.npy", array.name)
        or check["file"] != array.name
        or type(check["epochs"]) is not int
        or check["epochs"] != 1
        or type(check["mse"]) not in (int, float)
        or check["mse"] != values[0]
        or check["target"] != ndp.CASE.target
        or check.get("issue")
    ):
        raise ValueError("单轮试跑原始测试误差与任务记录不一致。")
    files["trial/test_mse_history.npy"] = raw
    files["trial/stdout.log"] = ndp_report.check_stdout(
        out.parent, run["duration_seconds"]
    )
    return {
        "job": root.name,
        "image": _built_image(workspace, tag),
        "tag": tag,
        "command": command,
        "epochs": 1,
        "mse": values[0],
        "paper_sha256": ndp.CASE.pdf_hash,
        "archive_sha256": ndp_trial.ARCHIVE_HASH,
    }


def verify_trial(job: Job) -> dict:
    """Recheck the GUI trial without invoking Docker or a model."""
    try:
        return _trial(job, {})
    except _BAD_RECORD as exc:
        raise ValueError("单轮试跑材料缺失或格式异常。") from exc


def publish(source: Path, job: Job, dest: Path) -> dict:
    """Verify before creating the destination, and never merge batches."""
    trial_files = {}
    try:
        trial = _trial(job, trial_files)
        data, records, files = ndp_report.verified_series(source)
    except _BAD_RECORD as exc:
        raise ValueError("原始评测材料缺失或格式异常。") from exc
    if any(data[key] != trial[key] for key in ("job", "image", "tag")):
        raise ValueError("评测批次与单轮试跑的任务或镜像不一致。")
    files.update(trial_files)
    report = ndp_report.render(data, records, files, trial=trial)
    dest = dest.absolute()
    if dest.exists() or dest.is_symlink():
        raise FileExistsError("目标报告目录已存在。")
    if dest.resolve() != dest:
        raise ValueError("报告目录含有重定向。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".publishing-", dir=dest.parent) as tmp:
        staging = Path(tmp) / "report"
        staging.mkdir()
        with ZipFile(
            staging / "evidence.zip", "x", compression=ZIP_DEFLATED
        ) as archive:
            for name, content in files.items():
                archive.writestr(name, content)
                target = staging / name
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(content)
        staging.rename(dest)
    return report
