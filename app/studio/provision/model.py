"""Studio uses only the connection explicitly saved in this application."""

from __future__ import annotations

import os
from pathlib import Path

from app import config

from .model_support import compat, diagnosis, service


class SetupError(RuntimeError):
    """A local configuration problem with a user-safe explanation."""


def _root() -> Path:
    local = os.getenv("LOCALAPPDATA") if os.name == "nt" else None
    base = Path(local) if local else Path.home() / ".local" / "share"
    root = base / "Paper2Run" / "Studio" / "model"
    if not root.is_absolute() or root.resolve().is_relative_to(config.PROJECT_ROOT):
        raise SetupError("应用数据目录不可用，请检查本机用户配置。")
    if root.resolve() != root:
        raise SetupError("应用数据目录包含重定向，请使用本机用户的私有目录。")
    return root


def _connection() -> service.Connection:
    item = service.current()
    if not item:
        raise SetupError("请先在设置中保存模型服务地址、模型和密钥。")
    return item


def agent_kwargs() -> dict:
    item = _connection()
    return {
        "model": item.model,
        "provider": item.provider,
        "runner": compat.runner(item),
    }


def probe() -> dict:
    """Do not decrypt credentials, invoke tools or send a provider request."""
    state = {"ready": False, "diagnosis_ready": False, "encrypted": os.name == "nt"}
    try:
        item = service.current()
    except (OSError, RuntimeError, ValueError):
        return {**state, "status": "error", "summary": "本机设置无法读取，请重新填写。"}
    if not item:
        return {**state, "status": "missing"}
    return {
        **state,
        "status": "ready",
        "ready": True,
        "diagnosis_ready": True,
        "connection": item.public(),
        "verified": service.verified(item),
    }


def diagnose(facts: dict) -> str:
    """One tool-free request after explicit authorization."""
    item = _connection()
    raw = compat.request(item, diagnosis.prompt(facts))
    return diagnosis.parse(raw, facts["available_actions"])
