"""Bounded model assistance for a user-reviewed build. The team agent owns builds."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.dsh_agent import DshAgentError, extract_json_object
from app.prompt_loader import PromptLoader
from app.reproduction.models import ReproductionAction

from .jobs import Job, public

CALL_LIMIT = 12
STALL_LIMIT = 4
BAD_PATH = "请求的文件超出可读取范围，未访问。"
REPEATED = "检查代码时重复请求相同的材料，未产生新的修复方案。已提前停止本轮模型调用。"


def _ask_about_checkout(question):
    text = question.casefold()
    if re.search(
        r"许可协议|许可证|授权码|重新下载|切换|更换|修改|上传|付费|凭据|密码|\bgpu\b|license|upgrade|switch|modify|upload|credential",
        text,
    ):
        return False
    return bool(
        re.search(
            r"检出|仓库.{0,28}(?:版本|路径|范围|权限|提交|目录|授权)|(?:目录|路径).{0,28}(?:授权|范围|仓库)|"
            r"(?:授权|允许).{0,26}(?:仓库|目录|路径)|commit\b|git\s+(?:rev-parse|head|版本)|"
            r"(?:repo|repository|checkout|path).{0,32}(?:scope|authori[sz]|version|root|directory|path|revision|allowed)",
            text,
        )
    )


def _fact(checkout):
    kind = "本地 Git 当前检出" if checkout["kind"] == "git" else "任务下载的代码快照"
    revision = checkout["revision"] or "未记录完整提交号，不得假定为具体提交"
    return (
        f"本机已核对本任务获准的仓库 {checkout['project']}。repo/ 表示该目录，仅限只读。"
        f"{kind}版本为 {revision}。该值不能证明论文发表时使用的版本。无需用户再次确认仓库范围或提交号。"
    )


def _allowed_file(repo: Path, workspace: Path, value: str) -> tuple[Path, str]:
    name = value.replace("\\", "/")
    parts = name.split("/")
    if (
        len(name) > 450
        or ":" in name
        or "\0" in name
        or any(
            p in ("", ".", "..") or p.startswith(".") or p.endswith((" ", "."))
            for p in parts
        )
    ):
        raise ValueError(BAD_PATH)
    if parts[0] == "repo":
        base = repo
        parts = parts[1:]
    elif name in {
        "Dockerfile",
        "environment_plan.json",
        "build.log",
        "build_result.json",
    }:
        base = workspace
    else:
        raise ValueError(BAD_PATH)
    if not parts or any(
        re.search(r"(?i)(?:credentials?|secrets?|id_rsa|^token$|\.(?:pem|key|pfx)$)", p)
        for p in parts
    ):
        raise ValueError(BAD_PATH)
    target = base.joinpath(*parts)
    if target.resolve() != target.absolute() or not target.resolve().is_relative_to(
        base.resolve()
    ):
        raise ValueError(BAD_PATH)
    return target, name


@dataclass
class Evidence:
    repo: Path
    workspace: Path
    cache: dict = field(default_factory=dict)
    reads: int = 0
    reused: int = 0
    latest: str = ""
    missing: str = ""

    def read(self, raw) -> tuple[str, bool]:
        try:
            path, key = _allowed_file(self.repo, self.workspace, raw or "")
            stamp = path.stat()
            self.missing = ""
            if not path.is_file() or stamp.st_size > 2_000_000:
                return "文件不存在或超过单次读取上限，请选择更小的文本文件。", False
            version = (
                stamp.st_size,
                stamp.st_mtime_ns,
                stamp.st_ctime_ns,
                stamp.st_ino,
            )
            self.latest = key
            old = self.cache.get(key)
            if old and old["stamp"] == version:
                self.reused += 1
                return (
                    f"已复用 {key} 的内容，见 evidence。请选择新的动作，不要重复读取。",
                    False,
                )
            with path.open("rb") as file:
                raw_bytes = file.read(2_000_001)
            if len(raw_bytes) > 2_000_000 or b"\0" in raw_bytes:
                return "不支持此文件类型或大小。", False
            digest = hashlib.sha256(raw_bytes).hexdigest()
            self.reads += 1
            self.cache[key] = {
                "stamp": version,
                "sha256": digest,
                "text": public_read(raw_bytes.decode("utf-8", errors="replace")),
            }
            return f"已核对 {key}，内容见 evidence。", not old or old[
                "sha256"
            ] != digest
        except FileNotFoundError:
            self.missing = key
            return f"仓库中未找到 {key}。请核对相对路径。", False
        except (OSError, ValueError, RuntimeError):
            return BAD_PATH, False

    def summary(self):
        # Keep all file identities visible and reserve the most room for the latest read.
        items = {}
        for name, row in self.cache.items():
            limit = 6000 if name == self.latest else 1250
            text = row["text"]
            items[name] = {
                "sha256": row["sha256"],
                "bytes": row["stamp"][0],
                "content": text
                if len(text) <= limit
                else text[: limit * 3 // 4] + "\n…\n" + text[-limit // 4 :],
            }
        return items


def public_read(text):
    return re.sub(
        r"(?i)(?:bearer\s+|(?:token|api[_-]?key|password)[=:\s]+)\S+|(?:sk-|ghp_|github_pat_)[\w-]{12,}",
        "[已隐藏]",
        text,
    )


def _action(kind, reason, **kw):
    return json.dumps({"action": kind, "reason": reason, **kw}, ensure_ascii=False)


class StudioRepair:
    """Pass the approved first build to the verified executor before using any model."""

    def __init__(self, job: Job, repo: Path, checkout: dict, agent, base):
        self.job = job
        self.repo = repo
        self.checkout = checkout
        self.agent = agent
        self.base = base
        self.memory = Evidence(repo, job.workspace / "environment")
        self.calls = self.duplicate_actions = self.builds = self.stalls = 0
        self.trace = []
        self.state = {}
        self.authorized = False
        self.cause = ""
        self.detail = ""
        self.last_recipe = ""
        self.proposal = None
        self.loader = PromptLoader()

    def counts(self):
        return {
            "base": self.base.status,
            "builds": self.builds,
            "calls": self.calls,
            "reads": self.memory.reads,
            "reused": self.memory.reused,
            "facts": self.duplicate_actions,
            "history": self.trace[-CALL_LIMIT:],
        }

    def event(self, kind, text):
        self.trace.append(kind)
        self.job.log("环境修复", text, build_progress=self.counts())

    def render_task(self, name, **kwargs):
        self.state = kwargs["state"]
        self.schema = kwargs["output_schema"]
        return self._prompt()

    def _prompt(self):
        state = {
            **self.state,
            "repository_path": "repo/",
            "checkout": _fact(self.checkout),
            "evidence": self.memory.summary(),
            "remaining_requests": CALL_LIMIT - self.calls,
            "recent_actions": self.trace[-8:],
            "consecutive_no_progress": self.stalls,
            "next_action": "使用 evidence 中已读取的版本及内容。只能修改 Dockerfile。修复后构建，不得原样重复失败构建。"
            "若材料不足，finish 并准确指出缺少什么。不要要求用户复述可查路径或版本。",
        }
        return self.loader.render_task(
            "reproduction_agent", state=state, output_schema=self.schema
        )

    def _stop(self, code, reason):
        self.cause = code
        self.detail = reason
        return _action("finish", reason, status="failed", summary=reason)

    def build(self, build, folder, tag):
        self.last_recipe = (folder / "Dockerfile").read_text(encoding="utf-8")
        self.builds += 1
        self.job.update(build_progress=self.counts())
        result = build(folder, tag)
        self.memory.cache.pop("build.log", None)
        self.memory.cache.pop("build_result.json", None)
        return result

    def progress(self, stage, message):
        self.job.check()
        if "等待 Agent 决策" not in message:
            self.job.log(stage, message)

    def _authorize_repair(self):
        if self.authorized:
            return True
        if self.job.state.get("consent") and self.job.current.started:
            return bool(self.agent)
        if not self.agent:
            return False
        attempt = self.state.get("last_build_result") or {}
        failure = public(attempt.get("error_summary", "")).strip()
        self.job.update(build_progress=self.counts())
        choice = self.job.ask(
            "环境修复",
            "实验镜像构建失败，训练尚未开始。"
            + (failure[:250] + "。" if failure else "")
            + f"可用模型分析构建日志与相关代码，最多 {CALL_LIMIT} 次模型请求，可能收费。修改后的构建内容需再次确认。",
            ["repair", "finish"],
        )
        self.authorized = choice["action"] == "repair"
        return self.authorized

    def __call__(self, prompt, workspace, session):
        if self.builds == 0:
            return _action(
                "docker_build", "已核对任务仓库和基础镜像，执行用户确认的原始构建。"
            )
        if self.builds >= 3:
            return self._stop("build_limit", "三次构建均未通过，已停止自动修复。")
        if self.proposal is not None:
            proposal, self.proposal = self.proposal, None
            if self.state.get("dockerfile") != proposal:
                return self._stop(
                    "invalid_change", "构建文件未能按修复方案写入，未开始下一次构建。"
                )
            return _action("docker_build", "已生成新的构建内容，交由用户确认后再构建。")
        if not self._authorize_repair():
            return self._stop(
                "build_failed", "已保留构建日志和环境方案，尚未进行模型修复。"
            )
        while self.calls < CALL_LIMIT:
            self.job.check()
            if self.stalls >= STALL_LIMIT:
                if self.memory.missing:
                    return self._stop(
                        "missing_file",
                        f"未找到 {self.memory.missing}，请核实文件是否随仓库提供。",
                    )
                return self._stop("cycle", REPEATED)
            self.calls += 1
            self.job.log(
                "环境修复",
                f"正在核对修复方案 · 模型请求 {self.calls}/{CALL_LIMIT}",
                build_progress=self.counts(),
            )
            try:
                raw = self.agent.run_agent_turn(
                    self._prompt(), workspace, f"{session}-{self.calls}"
                )
                action = ReproductionAction.model_validate(extract_json_object(raw))
            except (DshAgentError, ValueError, TypeError):
                return self._stop(
                    "invalid_action", "模型没有返回可执行的修复方案，未继续请求。"
                )
            except Exception:  # noqa: BLE001 - the shared loop would retry raised provider failures
                self.job.check()
                return self._stop(
                    "provider", "模型请求未完成，请检查服务连接和额度。已停止后续请求。"
                )
            self.job.check()
            if action.action == "read_file":
                note, progress = self.memory.read(action.path)
                self.stalls = 0 if progress else self.stalls + 1
                self.state["last_observation"] = note
                self.event(
                    "read" if progress else "reuse" if "复用" in note else "blocked",
                    note,
                )
                continue
            if action.action == "ask_human" and _ask_about_checkout(
                action.question or action.reason
            ):
                self.duplicate_actions += 1
                self.stalls += 1
                self.state["last_observation"] = _fact(self.checkout)
                self.event("checkout", "仓库范围和当前版本已由本机核实，无需再次输入。")
                continue
            if action.action == "write_file":
                if (
                    action.path != "Dockerfile"
                    or not action.content
                    or len(action.content) > 131072
                    or not re.search(r"(?im)^\s*FROM\s+\S+", action.content)
                ):
                    return self._stop(
                        "invalid_change",
                        "修复方案要求写入未经允许的文件，或未给出有效 Dockerfile。",
                    )
                self.memory.cache.pop("Dockerfile", None)
            if action.action in ("write_file", "docker_build"):
                previous = (workspace / "Dockerfile").read_text(encoding="utf-8")
                if (
                    action.action == "write_file"
                    and action.content.strip() == previous.strip()
                ) or (
                    action.action == "docker_build"
                    and previous.strip() == self.last_recipe.strip()
                ):
                    self.stalls += 1
                    self.state["last_observation"] = (
                        "本次内容与先前失败的方案相同。请更正 Dockerfile 或指出缺失条件。"
                    )
                    self.event("unchanged", "构建内容没有有效变化，未重复写入或构建。")
                    continue
            if action.action == "finish":
                return self._stop("model_stop", public(action.summary or action.reason))
            if action.action == "write_file":
                self.proposal = action.content.replace("\r\n", "\n").replace("\r", "\n")
                action = action.model_copy(update={"content": self.proposal})
            self.stalls = 0
            self.trace.append(action.action)
            return action.model_dump_json()
        return self._stop(
            "calls", "本轮模型请求已达到上限，保留现有方案，未继续计费请求。"
        )
