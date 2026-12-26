"""Single-user, local jobs. Only a pending question can accept a decision."""

from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from app.approval import HumanReviewCancelled
from app.dsh_agent import DshAgentError

ACTIVE = {"running", "waiting", "stopping"}
JOB_ID = re.compile(r"[0-9a-f]{16}")


class Conflict(RuntimeError):
    """A second tab, a stopped task or an expired decision."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def public(text: object) -> str:
    value = str(text).replace(str(Path.home()), "~")
    value = re.sub(
        r"(?i)(bearer\s+|(?:token|api[_-]?key|password)[=:\s]+)\S+", r"\1[隐藏]", value
    )
    return re.sub(r"(?:sk-|ghp_|github_pat_)[\w-]{12,}", "[隐藏]", value)[:1500]


def save_json(path: Path, value: object) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    temp.replace(path)


class Job:
    def __init__(self, directory: Path, state: dict):
        self.directory = directory
        self.state = state
        self.gate = threading.Condition()
        self.reply: dict | None = None

    @property
    def workspace(self) -> Path:
        return self.directory / "workspace"

    def _save(self, **updates) -> None:
        with self.gate:
            candidate = dict(
                self.state, **updates, updated=now(), version=self.state["version"] + 1
            )
            save_json(self.directory / "state.json", candidate)
            self.state = candidate
            self.gate.notify_all()

    def snapshot(self, brief=False) -> dict:
        with self.gate:
            if brief:
                brief_state = {
                    key: self.state[key]
                    for key in (
                        "id",
                        "title",
                        "source",
                        "status",
                        "stage",
                        "updated",
                        "version",
                        "created",
                    )
                }
                brief_state["experiment"] = (
                    self.state.get("plan") or self.state.get("result") or {}
                ).get("experiment_name", "")
                brief_state["checkpoint"] = self.state.get("checkpoint")
                brief_state["sample"] = self.state.get("sample")
                return brief_state
            # Return detached data: the HTTP thread serializes after unlocking.
            return json.loads(json.dumps(self.state))

    def check(self) -> None:
        with self.gate:
            if self.state["status"] == "stopping":
                raise HumanReviewCancelled("任务已由用户停止")

    def update(self, **updates) -> None:
        with self.gate:
            self.check()
            self._save(**updates)

    def log(self, stage: str, message: str, **updates) -> None:
        with self.gate:
            self.check()
            event = {"at": now(), "stage": stage, "text": public(message)}
            self.state["events"].append(event)
            with (self.directory / "events.jsonl").open("a", encoding="utf-8") as out:
                out.write(json.dumps(event, ensure_ascii=False) + "\n")
            self._save(events=self.state["events"][-120:], stage=stage, **updates)

    def ask(
        self,
        stage: str,
        question: str,
        actions: list[str],
        *,
        options: list[str] | None = None,
        **updates,
    ) -> dict:
        with self.gate:
            self.reply = None
            prompt = {
                "id": uuid.uuid4().hex,
                "text": question,
                "actions": actions,
                "options": options or [],
            }
            self.log(stage, question, status="waiting", prompt=prompt, **updates)
            self.gate.wait_for(
                lambda: self.reply is not None or self.state["status"] == "stopping"
            )
            self.check()
            assert self.reply is not None
            return self.reply

    def decide(self, body: dict) -> None:
        with self.gate:
            prompt = self.state["prompt"]
            if (
                self.state["status"] != "waiting"
                or not prompt
                or prompt["id"] != body.get("prompt")
            ):
                raise Conflict("这一步已经处理，请查看最新进度。")
            action, value = body.get("action"), body.get("value", "")
            if (
                action not in prompt["actions"]
                or not isinstance(value, str)
                or len(value) > 3000
            ):
                raise ValueError("请选择当前可用的操作，内容限 3000 字。")
            if (
                action in {"choose", "approve", "entry"}
                and value not in prompt["options"]
            ):
                raise ValueError("请从当前候选中选择。")
            if action in {"answer", "revise", "rename", "manual"} and not value.strip():
                raise ValueError("请先填写内容。")
            self.reply = {"action": action, "value": value.strip()}
            self._save(prompt=None, status="running")
            self.gate.notify_all()

    def stop(self) -> None:
        with self.gate:
            if self.state["status"] not in {"waiting", "running"}:
                raise Conflict("任务正在停止或已经结束。")
            self._save(status="stopping", prompt=None)
            self.gate.notify_all()

    def run(self, target: Callable[[Job], None]) -> None:
        end = "finished"
        error = ""
        try:
            target(self)
        except HumanReviewCancelled:
            end = "stopped"
        except (DshAgentError, ValidationError) as exc:
            end = "error"
            if self.state.get("checkpoint") in {"analysis", "environment", "review"}:
                saved = (self.workspace / "reviewed.json").is_file()
                progress = "论文信息已保存。" if saved else "已保留原来的任务。"
                error = f"模型未返回符合要求的完整结果。{progress}请核对模型设置后再试，重新请求可能收费。"
            else:
                error = (
                    public(exc)
                    if not isinstance(exc, DshAgentError)
                    else "模型没有返回完整的论文信息，请检查配置后再试。"
                )
        except Exception as exc:  # noqa: BLE001 - worker boundary must always leave ACTIVE
            end, error = "error", public(exc) or type(exc).__name__
        with self.gate:
            if self.state["status"] == "stopping":
                end, error = "stopped", ""
            self._save(status=end, prompt=None, error=error)


class Jobs:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self.series_owner: str | None = None
        for path in self.root.glob("*/state.json"):
            if not JOB_ID.fullmatch(
                path.parent.name
            ) or not path.resolve().is_relative_to(self.root):
                continue
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                if state.get("id") != path.parent.name or state.get("schema") != 1:
                    continue
                job = Job(path.parent, state)
                if state["status"] in ACTIVE:
                    job._save(
                        status="interrupted",
                        prompt=None,
                        error="本地服务曾中断。已保留完成的步骤，继续时需要重新确认。",
                    )
                self.jobs[state["id"]] = job
            except (OSError, ValueError, KeyError, AttributeError):
                continue

    def list(self) -> list[dict]:
        with self.lock:
            rows = [j.snapshot(brief=True) for j in self.jobs.values()]
        return sorted(rows, key=lambda row: row["updated"], reverse=True)

    def require_idle(self) -> None:
        """Call under the same lock as the start or resume operation."""
        if self.series_owner:
            raise Conflict("已有正式实验正在运行。请等它完成，或先在实验页暂停。")
        if any(job.state["status"] in ACTIVE for job in self.jobs.values()):
            raise Conflict("已有任务进行中，请先完成或停止该任务。")

    def resume(self, job, version, target):
        with self.lock, job.gate:
            if job.state["version"] != version or not job.state.get("checkpoint"):
                raise Conflict("进度已改变，请刷新后再试。")
            self.require_idle()
            job._save(status="running", prompt=None, error="", needs_human=None)
            threading.Thread(
                target=job.run, args=(target,), daemon=True, name=job.directory.name
            ).start()

    def start(self, source: str, title: str, target: Callable[[Job], None]) -> Job:
        with self.lock:
            self.require_idle()
            key = uuid.uuid4().hex[:16]
            job = Job(
                self.root / key,
                {
                    "schema": 1,
                    "id": key,
                    "version": 0,
                    "created": now(),
                    "source": source,
                    "title": title[:320],
                    "status": "running",
                    "stage": "准备",
                    "prompt": None,
                    "events": [],
                    "error": "",
                },
            )
            job.workspace.mkdir(parents=True)
            job.log("准备", "任务已创建")
            self.jobs[key] = job
            threading.Thread(
                target=job.run, args=(target,), daemon=True, name=key
            ).start()
            return job
