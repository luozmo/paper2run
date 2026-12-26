"""Only locally enumerated actions are executable. Diagnostics never supply commands."""

from __future__ import annotations

import json
import secrets
import subprocess
import threading
import time
from pathlib import Path

from ..jobs import Conflict, now, public, save_json
from . import model, windows
from .windows import storage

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
        self.preference = root / "volumes.json"
        self.layout = None
        self.cached = None
        self.placement = None
        self.target_id = None
        self.choice = None
        if self.preference.is_file():
            try:
                saved = json.loads(self.preference.read_text(encoding="utf-8"))
                self.choice = saved if isinstance(saved, dict) else None
            except (ValueError, OSError):
                pass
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
        if (
            self.last.get("restart_required")
            and self.last.get("action") in {"install_wsl", "update_wsl"}
            and system.get("platform") is True
            and system.get("hypervisor") is True
            and system.get("restart_required") is False
        ):
            self.last.update(
                restart_required=False,
                message="已确认重启生效。Windows 虚拟机平台正在运行。",
            )
        self.layout = None
        if self.engine is windows and system.get("supported") and system.get("build"):
            phase = (
                "platform"
                if system.get("action") in ("install_wsl", "update_wsl")
                else "docker"
            )
            installing = system.get("action") in {
                "install_docker",
                "install_wsl",
                "update_wsl",
            }
            if installing or self.choice:
                try:
                    self.layout = storage.scan(self.choice, phase=phase)
                    if system.get("arch") == "amd64":
                        self._inspect_packages(system, phase)
                    if self.placement != self._binding():
                        self.placement = self._binding()
                        self.target_id = secrets.token_hex(16)
                except (ValueError, windows.actions.StepError, OSError) as exc:
                    if installing:
                        system["space_warning"] = (
                            str(exc)
                            if not isinstance(exc, OSError)
                            else "请重新核实目标文件夹的访问权限。"
                        )
                        system["reset"] = True
                if self.layout:
                    layout = {k: v for k, v in self.layout.items() if k != "volume_ids"}
                    layout["editable"] = installing
                    layout["target_id"] = self.target_id
                    if (
                        installing
                        and layout["shortage"]
                        and not system.get("space_warning")
                    ):
                        system["space_warning"] = layout["shortage"]
                    if not installing:
                        layout["actual"] = storage.inspection(
                            self.layout, windows.inventory().desktop
                        )
                    system["storage"] = layout
        actions = {}
        for item in model_info["actions"]:
            if item in MODEL_ACTIONS:
                actions[item] = MODEL_ACTIONS[item]
        if system.get("action") in SYSTEM:
            detail = system["detail"]
            if self.layout and system["action"] in {
                "install_wsl",
                "update_wsl",
                "install_docker",
            }:
                paths = self.layout["paths"]
                detail += f" 本次临时工作区 {paths['scratch']}。"
                if system["action"] == "install_docker":
                    if self.layout.get("package_ready"):
                        detail = detail.replace("将从 Docker 官网下载安装包并核对数字签名", "将复用本机已验证的官方安装包，并在启动前复核签名")
                    detail += f" 程序 {paths['program']}。镜像与容器 {paths['disk']}。"
            actions[system["action"]] = (system["label"], detail)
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

    def _inspect_packages(self, system, phase):
        for alternate in (False, True):
            self.layout["alternate"] = alternate
            package = windows.actions.cache_file(self.layout)
            try:
                if not package.exists():
                    return
                if package.resolve() != package:
                    raise ValueError("缓存路径重定向")
                stamp = (package, package.stat().st_size, package.stat().st_mtime_ns)
                if self.cached != stamp:
                    if not windows.actions._matches(package):
                        raise ValueError("校验值不符")
                    with windows.actions._verified(package):
                        self.cached = stamp
                self.layout = storage.scan(
                    self.layout["selected"], phase=phase, cached=True
                )
                self.layout.update(package_ready=True, alternate=alternate)
                return
            except (
                ValueError,
                windows.actions.StepError,
                OSError,
                subprocess.TimeoutExpired,
            ):
                self.layout["cache_issue"] = (
                    "已有安装包无法核验，保留原文件，改用独立备用位置。"
                )
        self.layout["cache_issue"] = (
            "主、备用安装包均无法核验，请检查网络、系统时间或改选临时盘。"
        )
        self.layout["cache_blocked"] = True
        if phase == "docker":
            system["space_warning"] = self.layout["cache_issue"]

    def add_package(self, stream, length, target_id):
        with self.lock:
            if self.engine is not windows or self.last.get("running"):
                raise Conflict("请在当前操作结束后再试。")
            before = self._binding()
            system = self.view(refresh=True)["system"]
            if (
                not self.layout
                or not target_id
                or target_id != self.target_id
                or self.layout.get("cache_blocked")
                or system.get("arch") != "amd64"
                or not system["storage"]["editable"]
                or (before and before != self._binding())
            ):
                raise Conflict("目标已变化，请重新选择。")
            self.ticket = None
            try:
                windows.actions.import_package(self.layout, stream, length)
                self.choice = self.layout["selected"]
                save_json(self.preference, self.choice)
            except subprocess.TimeoutExpired:
                raise ValueError("签名检查超时，请检查网络后重试。") from None
            except windows.actions.StepError as exc:
                raise ValueError(str(exc)) from None
            return self.view(refresh=True)

    def preferences(self, choice):
        with self.lock:
            if self.last.get("running") or self.engine is not windows:
                raise Conflict("当前不能更改路径。")
            info = self.view(refresh=True)["system"]
            if info["action"] not in {"install_wsl", "update_wsl", "install_docker"}:
                raise Conflict("已安装的程序和数据不会自动迁移。")
            plan = storage.scan(
                choice,
                phase="docker" if info["action"] == "install_docker" else "platform",
            )
            self.ticket = None
            self.choice = plan["selected"]
            save_json(self.preference, self.choice)
            return self.view(refresh=True)

    def _binding(self):
        if self.layout is None:
            return None
        return (
            storage.fingerprint(self.layout),
            self.layout.get("alternate"),
            self.layout.get("package_ready"),
        )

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
                self._binding(),
            )
            return {"ticket": ticket, "action": action, **info["actions"][action]}

    def confirm(self, action, ticket):
        with self.lock:
            if not self.ticket or (action, ticket) != self.ticket[:2]:
                raise Conflict("授权已失效，请重新核对操作。")
            previous, issued, location, binding = self.ticket[2:]
            self.ticket = None
            if time.monotonic() - issued > 120:
                raise Conflict("本次确认已超过 2 分钟，未执行操作。请重新核对后确认。")
            self.view(refresh=True)
            if action in SYSTEM and self.current["system"].get("space_warning"):
                raise Conflict(self.current["system"]["space_warning"]+"。未执行操作。")
            if (
                self.last.get("running")
                or action not in self.current["actions"]
                or self.facts != previous
                or binding != self._binding()
                or (action == "install" and location != self.current["model"].get("install_location"))
            ):
                raise Conflict("本机状态已变化，请重新检查。")
            if (
                action in {"install_docker", "install_wsl", "update_wsl"}
                and self.layout
            ):
                self.choice = self.layout["selected"]
                save_json(self.preference, self.choice)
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
                save_json(self.file, self.last)

        advice = None
        try:
            if action == DIAGNOSIS:
                advice = safe_advice(
                    self.provider.diagnose(facts), facts["available_actions"]
                )
                result = {"ok": True, "message": "已生成建议，尚未执行任何修改。"}
            else:
                handler = self.engine if action in SYSTEM else self.provider
                if handler is windows and action in {
                    "install_docker",
                    "install_wsl",
                    "update_wsl",
                }:
                    if self.layout is None:
                        raise ValueError("尚未核对存储位置。")
                    result = handler.perform(action, progress, layout=self.layout)
                else:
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
                status=result.get("status", ""),
                message=public(result.get("message", "操作结束")),
                restart_required=bool(result.get("restart_required")),
                at=now(),
            )
            save_json(self.file, self.last)
            self.current = {}
