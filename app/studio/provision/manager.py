"""Only locally enumerated actions are executable. Diagnostics never supply commands."""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path

from ..jobs import Conflict, now, public, save_json
from . import model, windows

MODEL_ACTIONS = {
    "install": (
        "准备模型组件",
        "下载并检查应用专用的运行组件。只写入本地应用目录和临时目录，不会调用模型。",
    ),
    "configure": (
        "配置模型凭据",
        "在独立本机窗口填写密钥。按模型服务原生格式以明文存入仅当前 Windows 账户可访问的目录，同账户进程仍可读取。浏览器不接收密钥。",
    ),
    "verify": ("验证模型组件", "检查本地运行组件及凭据文件状态，不向模型发送内容。"),
}
SYSTEM = {"install_wsl", "update_wsl", "install_docker", "start_docker", "check_docker"}
DIAGNOSIS = "diagnose"
ISSUES = {
    "network": ("网络", "连接", "超时", "代理", "下载失败", "network"),
    "permission": ("权限", "管理员", "拒绝", "permission"),
    "version": ("版本", "version"),
    "virtualization": ("虚拟化", "bios", "virtualization"),
    "restart": ("重启", "restart"),
    "missing": ("缺少", "missing", "未找到"),
    "unavailable": ("不可用", "unavailable"),
}


def classify(message):
    for issue, clues in ISSUES.items():
        if any(k in message.lower() for k in clues):
            return issue
    return "unknown"


def safe_advice(raw, allowed):
    answer = json.loads(raw)
    if not isinstance(answer, dict) or answer.get("next") not in [*allowed, "none"]:
        raise ValueError("建议不在本机可执行范围内。")
    for key in ("cause", "why"):
        if not isinstance(answer.get(key), str) or not 1 <= len(answer[key]) <= 500:
            raise ValueError("诊断结果格式不符。")
    return {
        "cause": public(answer["cause"]),
        "why": public(answer["why"]),
        "next": answer["next"],
    }


class Setup:
    def __init__(self, root: Path, *, engine=windows, provider=model):
        self.file = root / "setup.json"
        self.engine = engine
        self.provider = provider
        self.lock = threading.RLock()
        self.ticket = None
        self.current = {}
        self.last = {}
        self.advice = None
        self.facts = {}
        if self.file.is_file():
            try:
                record = json.loads(self.file.read_text(encoding="utf-8"))
                if isinstance(record, dict):
                    self.last = record
            except (ValueError, OSError):
                pass
        if self.last.get("running"):
            self.last.update(
                running=False,
                ok=False,
                message="上次准备中断。已保留论文，请重新检查后再继续。",
            )
            save_json(self.file, self.last)

    def _probe(self):
        model_info = self.provider.probe()
        system = self.engine.probe()
        if self.engine is windows and system.get("action") in {
            "install_docker",
            "install_wsl",
            "update_wsl",
        }:
            try:
                self.engine.actions.require_space(
                    docker=system["action"] == "install_docker"
                )
            except self.engine.actions.StepError as exc:
                system["space_warning"] = str(exc)
        actions = {}
        for item in model_info["actions"]:
            if item in MODEL_ACTIONS:
                actions[item] = MODEL_ACTIONS[item]
        if system.get("action") in SYSTEM:
            actions[system["action"]] = (system["label"], system["detail"])
        if "install" in actions and model_info.get("install_note"):
            label, description = actions["install"]
            actions["install"] = (label, description + " " + model_info["install_note"])
        if model_info.get("diagnosis_ready") and not self.last.get("ok", True):
            actions[DIAGNOSIS] = (
                "请求 AI 诊断",
                "将发送组件就绪状态、失败类别和可选动作给 DeepSeek，可能产生费用。不会发送论文、日志、文件路径或执行修复。",
            )
        self.facts = {
            "model_ready": bool(model_info["ready"]),
            "docker_cli": bool(system["cli"]),
            "engine_ready": bool(system["ready"]),
            "restart_required": bool(
                system["restart_required"] or self.last.get("restart_required", False)
            ),
            "issue": classify(self.last.get("message", "")),
            "last_action": self.last.get("action")
            if self.last.get("action") in SYSTEM | set(MODEL_ACTIONS)
            else "none",
            "available_actions": [a for a in actions if a != DIAGNOSIS],
        }
        self.current = {
            "model": model_info,
            "system": system,
            "actions": {k: {"label": v[0], "detail": v[1]} for k, v in actions.items()},
        }

    def view(self, refresh=False):
        with self.lock:
            if not self.current or (refresh and not self.last.get("running")):
                self._probe()
            return {**self.current, "last": dict(self.last), "advice": self.advice}

    def prepare(self, action):
        with self.lock:
            if self.last.get("running"):
                raise Conflict("正在准备，请稍候。")
            info = self.view(refresh=True)
            if not isinstance(action, str) or action not in info["actions"]:
                raise Conflict("当前状态已变化，请重新检查。")
            ticket = secrets.token_urlsafe(24)
            if action in SYSTEM and info["system"].get("space_warning"):
                raise Conflict(info["system"]["space_warning"])
            self.ticket = (
                action,
                ticket,
                dict(self.facts),
                time.monotonic(),
                info["model"].get("install_location"),
            )
            return {"ticket": ticket, "action": action, **info["actions"][action]}

    def confirm(self, action, ticket):
        with self.lock:
            if not self.ticket or (action, ticket) != self.ticket[:2]:
                raise Conflict("授权已失效，请重新核对操作。")
            previous, issued, location = self.ticket[2:]
            self.ticket = None
            self.view(refresh=True)
            if (
                time.monotonic() - issued > 120
                or self.last.get("running")
                or action not in self.current["actions"]
                or self.facts != previous
                or location != self.current["model"].get("install_location")
            ):
                raise Conflict("本机状态已变化，请重新检查。")
            self.advice = None
            self.last = {
                "at": now(),
                "action": action,
                "running": True,
                "message": "正在准备…",
            }
            save_json(self.file, self.last)
            threading.Thread(
                target=self._work, args=(action, previous), daemon=True
            ).start()
            return self.view()

    def _work(self, action, facts):
        def progress(text):
            with self.lock:
                self.last["message"] = public(text)

        advice = None
        try:
            if action == DIAGNOSIS:
                advice = safe_advice(
                    self.provider.diagnose(facts), facts["available_actions"]
                )
                result = {"ok": True, "message": "已生成建议，尚未执行任何修改。"}
            else:
                handler = self.engine if action in SYSTEM else self.provider
                result = handler.perform(action, progress)
        except Exception:  # noqa: BLE001 - never forward subprocess or provider text
            result = {
                "ok": False,
                "message": "本次操作未完成，请检查网络、权限和凭据状态再试。",
            }
        with self.lock:
            self.advice = advice
            self.last.update(
                running=False,
                ok=bool(result.get("ok")),
                message=public(result.get("message", "操作结束")),
                restart_required=bool(result.get("restart_required")),
                at=now(),
            )
            save_json(self.file, self.last)
            self.current = {}
