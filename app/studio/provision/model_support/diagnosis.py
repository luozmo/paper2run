"""One optional, user-authorized text request. Never use a pre-existing DSH account."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path

import httpx

from app import config

from .runtime import SetupError

_ACTIONS = {
    "install_wsl",
    "update_wsl",
    "install_docker",
    "start_docker",
    "check_docker",
    "install",
    "configure",
    "verify",
}
_ISSUES = {
    "network",
    "permission",
    "version",
    "virtualization",
    "restart",
    "missing",
    "unavailable",
    "unknown",
}
_FLAGS = {"model_ready", "docker_cli", "engine_ready", "restart_required"}
_PROFILE = re.compile(
    rb'version: 1\nrefs:\n  DEEPSEEK_API_KEY: "(sk-[A-Za-z0-9_-]{16,200})"\n'
)
_SYSTEM = (
    "你在帮助用户诊断 Paper2Run 本机运行环境。只根据提供的状态判断。"
    '只返回一个 JSON 对象 {"cause":"简短中文原因","next":"动作代号","why":"简短中文说明"}。'
    "next 必须是 available_actions 中的一项或 none。不确定时请说明。"
    "不要给出代码、命令、网址或本机路径，不索取密钥，不声称已执行任何操作。"
)


def is_private(home: Path) -> bool:
    """Metadata only. A dedicated Studio marker distinguishes other DSH homes."""
    path = home / ".credentials.yaml"
    marker = home / ".studio-managed"
    try:
        info = path.lstat()
        return (
            home.resolve() == home
            and path.resolve() == path
            and marker.is_file()
            and marker.resolve() == marker
            and stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and 40 <= info.st_size <= 260
        )
    except (OSError, RuntimeError):
        return False


def _validate(facts: dict) -> None:
    valid = (
        type(facts) is dict
        and facts.keys() == _FLAGS | {"last_action", "issue", "available_actions"}
        and all(type(facts[key]) is bool for key in _FLAGS)
        and type(facts["last_action"]) is str
        and facts["last_action"] in _ACTIONS | {"none"}
        and type(facts["issue"]) is str
        and facts["issue"] in _ISSUES
        and type(facts["available_actions"]) is list
        and len(facts["available_actions"]) <= len(_ACTIONS)
        and all(type(a) is str and a in _ACTIONS for a in facts["available_actions"])
    )
    if not valid:
        raise SetupError("诊断数据不符合预期，未发送请求。")


def _request(home: Path, facts: dict) -> str:
    with (home / ".credentials.yaml").open("rb") as source:
        profile = _PROFILE.fullmatch(source.read(261))
    if profile is None:
        raise ValueError
    key = profile.group(1).decode("ascii")
    body = {
        "model": "deepseek-flash",
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": json.dumps(facts, sort_keys=True)},
        ],
        "response_format": {"type": "json_object"},
        "tool_choice": "none",
        "thinking": {"type": "disabled"},
        "max_tokens": 320,
        "stream": False,
    }
    with httpx.stream(
        "POST",
        "https://api.deepseek.com/chat/completions",
        headers={"Authorization": "Bearer " + key},
        json=body,
        timeout=httpx.Timeout(20, connect=5),
        trust_env=False,
        follow_redirects=False,
    ) as response:
        if response.status_code != 200:
            raise ValueError
        data = bytearray()
        for chunk in response.iter_bytes(chunk_size=4096):
            data.extend(chunk)
            if len(data) > 16_384:
                raise ValueError

    choice = json.loads(data)["choices"][0]
    message = choice["message"]
    raw = message["content"]
    if (
        choice["finish_reason"] != "stop"
        or message.get("tool_calls")
        or type(raw) is not str
        or len(raw) > 1200
    ):
        raise ValueError
    result = json.loads(raw)
    if (
        type(result) is not dict
        or result.keys() != {"cause", "next", "why"}
        or any(type(v) is not str or not v.strip() or key in v for v in result.values())
        or result["next"] not in [*facts["available_actions"], "none"]
    ):
        raise ValueError
    return json.dumps(result, ensure_ascii=False)


def request(home: Path, facts: dict) -> str:
    _validate(facts)
    if config.DSH_PROVIDER != "deepseek-official" or not is_private(home):
        raise SetupError("诊断只使用在本机配置窗口中保存的官方 DeepSeek 密钥。")
    try:
        return _request(home, facts)
    except Exception:  # noqa: BLE001, S110 - keep SDK response and credentials out of exceptions
        # Never expose a response, a credential parser error or an HTTP request.
        pass
    raise SetupError("未能完成本次诊断，请检查本机密钥和网络后重试。")
