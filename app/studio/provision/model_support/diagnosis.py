"""Validate the limited facts and actions for an optional diagnosis."""

import json

_ACTIONS = {
    "install_wsl",
    "update_wsl",
    "install_docker",
    "start_docker",
    "check_docker",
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
_SYSTEM = (
    "你在帮助用户诊断 Paper2Run 本机运行环境。只根据提供的状态判断。"
    '只返回一个 JSON 对象 {"cause":"简短中文原因","next":"动作代号","why":"简短中文说明"}。'
    "next 必须是 available_actions 中的一项或 none。不确定时请说明。"
    "不要给出代码、命令、网址或本机路径，不索取密钥，不声称已执行任何操作。"
)


def prompt(facts: dict) -> str:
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
        raise ValueError("诊断数据不符合预期，未发送请求。")
    return _SYSTEM + "\n" + json.dumps(facts, sort_keys=True)


def parse(raw: str, allowed: list[str]) -> str:
    if len(raw) > 1800:
        raise ValueError("诊断回复过长。")
    result = json.loads(raw)
    if (
        type(result) is not dict
        or result.keys() != {"cause", "why", "next"}
        or any(
            type(v) is not str or not v.strip() or len(v) > 500 for v in result.values()
        )
        or result["next"] not in [*allowed, "none"]
    ):
        raise ValueError("诊断回复无效，未执行任何操作。")
    return raw
