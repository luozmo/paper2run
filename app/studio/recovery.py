"""Non-sensitive progress, including presentation of previous Studio checkpoints."""

from __future__ import annotations

import json
import re
import shutil
import uuid

from .jobs import Job


def preserve_previous(path):
    """The upstream executor replaces these files at the start of a new attempt."""
    saved = path / ("previous-" + uuid.uuid4().hex[:12])
    for file in (
        path / "Dockerfile",
        path / "environment_plan.json",
        path / "agent_events.jsonl",
        path / "preflight.json",
        path / "preflight_pull.log",
        path / "build.log",
        path / "build_result.json",
        *path.glob("agent_prompt_*.md"),
    ):
        if file.exists() and file.resolve() != file.absolute():
            raise ValueError("环境历史记录指向了任务目录外部，已停止构建。")
        if file.is_file():
            saved.mkdir(exist_ok=True)
            shutil.copyfile(file, saved / file.name)


BASE = {
    "pulled": "已下载基础镜像",
    "local": "已找到本地基础镜像",
    "unavailable": "基础镜像不可用",
    "unknown": "基础镜像需重新核对",
}
CAUSES = {
    "legacy_loop": "上次检查代码时反复请求相同的文件，未能继续。本次由程序核对仓库版本，无需再次填写。核对后由你确认是否构建。",
    "legacy_limit": "旧版环境检查达到步骤上限。现在可从已保存的方案继续，先核对本机仓库。",
    "base": "基础镜像不可用。请检查网络和镜像来源，再核对构建。",
    "build_failed": "实验镜像未能完成构建，已保留构建日志。",
    "cycle": "重复读取已核对的文件后仍无新的修复进展，已停止本轮模型请求。请核对构建日志和环境方案。",
    "missing_file": "检查代码时未找到所需文件，已停止本轮模型请求。",
    "provider": "模型请求失败，本轮修复已停止。请检查服务连接与用量。",
    "build_limit": "本轮构建次数已用完。请检查构建日志和依赖，处理后再继续。",
    "calls": "本轮模型请求达到上限。请核对构建日志和现有环境方案。",
    "invalid_action": "模型返回的修复动作无效，已停止后续请求。",
    "invalid_change": "修复内容没有通过文件检查，未应用这次改动。",
    "model_stop": "模型未能完成修复。请根据保留的构建日志检查环境方案。",
    "repository": "无法确认本机代码与授权仓库一致，已停止构建。",
    "connection": "未连接到可用的本机 Linux 实验环境。已保存进度。",
    "interrupted": "本地服务中断，重新确认后才能继续。",
    "access": "环境需要额外权限或费用。请核对实验使用条件，选择可用的方案。",
    "environment": "未能核对已确认的计划或环境方案。请先恢复所缺文件。",
}


def _legacy(state):
    text = state.get("error", "")
    if "exceeded max steps" not in text.lower() and "最大步数" not in text:
        return ""
    events = [
        str(e.get("text", "")) for e in state.get("events", []) if isinstance(e, dict)
    ]
    return "legacy_loop" if any("重复读取" in msg for msg in events) else "legacy_limit"


def inspect(state, job=None):
    if state.get("source") not in {"pdf", "dsh"} or (
        state.get("trial") and state.get("blocker") != "connection"
    ):
        return None
    phase = state.get("checkpoint")
    if phase not in {"build", "execution", "environment", "review", "analysis"}:
        return None
    progress = state.get("build_progress") or {}
    code = state.get("blocker") or _legacy(state)
    if (
        not code
        and state.get("status") in {"error", "interrupted"}
        and phase == "build"
    ):
        code = "interrupted" if state["status"] == "interrupted" else "build_failed"
    if code not in CAUSES or state.get("status") in {"running", "waiting", "stopping"}:
        return None
    base = progress.get("base", "unknown")
    counts = {
        key: value
        for key in ("builds", "calls", "reads", "reused", "facts")
        if type(value := progress.get(key)) is int and 0 <= value <= 100
    }
    if code.startswith("legacy"):
        events = [
            str(e.get("text", ""))
            for e in state.get("events", [])
            if isinstance(e, dict)
        ]
        counts["skipped"] = sum("跳过重复读取" in e for e in events)
        if any(
            re.search("基础镜像.*(已下载|拉取成功|下载成功|已拉取)|成功.*基础镜像", e)
            for e in events
        ):
            base = "pulled"
    if job and base == "unknown":
        path = job.workspace / "environment" / "preflight.json"
        try:
            if path.resolve() == path.absolute() and path.stat().st_size < 64000:
                saved = json.loads(path.read_bytes()).get("status")
                if isinstance(saved, str) and saved in BASE:
                    base = saved
        except (ValueError, AttributeError, RecursionError, OSError):
            pass
    return {
        "code": code,
        "phase": phase,
        "base": base if base in BASE else "unknown",
        "counts": counts,
    }


def view(state, job=None):
    item = inspect(state, job)
    if not item:
        return None
    message = CAUSES[item["code"]]
    if item["code"] == "connection":
        message = state.get("connection_issue") or message
    return {**item, "message": message, "base_label": BASE[item["base"]]}


def export(job: Job):
    state = job.snapshot()
    report = inspect(state, job)
    if not report:
        raise KeyError("diagnostics")
    return json.dumps(
        {
            "version": 1,
            **report,
            "plan_saved": bool(state.get("plan")),
            "environment_saved": (
                job.workspace / "environment" / "environment_plan.json"
            ).is_file(),
            "pending_training": state.get("checkpoint")
            in {"environment", "build", "execution"},
        },
        ensure_ascii=False,
        indent=2,
    ).encode()


def local_ready(job, setup, *, force=False, required=True):
    status = setup.view(refresh=True)["system"]
    engine = getattr(setup, "engine", None)
    check = getattr(engine, "check_local", None)
    ensure = getattr(engine, "ensure_local", None)
    if status["ready"] and (not force or not (check or ensure)):
        if job.state.get("blocker") == "connection":
            job.update(blocker=None, connection_issue=None)
        return True
    issue = status.get("message") or CAUSES["connection"]
    if status.get("action") in {"check_docker", "start_docker"}:
        def progress(text):
            job.log("环境预检", text)

        if ensure and getattr(job.current, "started", False):
            issue = ensure(progress, check_cancel=job.check)
            job.check()
        elif check and check(progress):
            issue = ""
        if not issue:
            job.update(blocker=None, connection_issue=None)
            return True
    if required:
        job.log("等待准备", issue, blocker="connection", connection_issue=issue)
    return False
