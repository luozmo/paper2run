"""A single, tool-free HTTP request per PaperAnalysisAgent runner call."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import httpx
import asyncio
from ...jobs import check_active
from app.approval import HumanReviewCancelled

from app import config
from app.dsh_agent import DshAgentError, extract_json_object
from app.reproduction import EnvironmentPlan

from . import service

_MAX_RESPONSE = 16 * 1024 * 1024
TEST_PROMPT = "Please reply with just OK."
_INSTRUCTIONS = "Follow the user's instructions accurately. When a JSON schema is provided, return only a complete valid JSON object matching it."
_INCOMPLETE = "模型输出没有完整结束。请检查网络或模型的输出长度限制，再决定是否重试。"


class ModelError(RuntimeError):
    """Only fixed, safe messages may leave the transport."""


def _status(code):
    if code == 401:
        return "服务没有接受这把密钥（401）。请确认地址和密钥来自同一个服务商。"
    if code == 403:
        return "服务拒绝访问（403）。请先核对服务地址，再检查账户和模型权限。"
    if code == 402:
        return "服务提示余额或额度不足，请向服务商核对。"
    if code in (404, 405):
        return "没有找到模型或接口。请核对 API 地址、模型名称和接口类型。"
    if code in (408, 504):
        return "服务响应超时。请求可能已计费，请稍后检查。"
    if code == 413:
        return "发送的内容过长，请选择支持更长输入的模型。"
    if code == 429:
        return "服务暂时限流或额度已用完，请检查用量后稍候再试。"
    if code in (400, 422):
        return "服务不接受当前请求。请核对模型名称、接口类型和流式返回选项。"
    if 300 <= code < 400:
        return "服务要求跳转。为保护密钥，请直接填写最终的 API 地址。"
    if 500 <= code < 600:
        return "服务暂时不可用，请稍后再试。"
    return "模型请求没有成功，请检查服务配置。"


def list_models(item: service.Connection, *, transport=None) -> list[str]:
    """Read the service catalog, never start a completion or follow redirects."""
    try:
        key = item.open_key()
        with (
            httpx.Client(
                trust_env=False,
                follow_redirects=False,
                transport=transport,
                timeout=httpx.Timeout(20, connect=10),
            ) as client,
            client.stream(
                "GET",
                item.base + "/models",
                headers={
                    "Authorization": "Bearer " + key,
                    "Accept": "application/json",
                },
            ) as reply,
        ):
            if reply.status_code in (404, 405, 501):
                raise ModelError(
                    "此地址没有提供模型列表。请核对 API 地址，或从服务商后台获取模型名称。"
                )
            if not reply.is_success:
                raise ModelError(_status(reply.status_code))
            raw = bytearray()
            for chunk in reply.iter_bytes():
                if len(raw) + len(chunk) > 2 * 1024 * 1024:
                    raise ModelError("模型列表过大，请手动填写模型名称。")
                raw.extend(chunk)
        data = json.loads(raw)
        entries = (
            data.get("data", data.get("models")) if isinstance(data, dict) else data
        )
        if not isinstance(entries, list):
            raise TypeError()
        names = set()
        for entry in entries:
            name = entry.get("id") if isinstance(entry, dict) else entry
            if service.valid_model(name) and key not in name:
                names.add(name)
        if not names:
            raise ModelError(
                "服务没有返回可选模型。请检查密钥权限，或手动填写模型名称。"
            )
        return sorted(names, key=str.casefold)
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        raise ModelError(
            "未能连接模型列表。请检查地址、网络和证书，或手动填写模型名称。"
        ) from None
    except (ValueError, TypeError, RecursionError):
        raise ModelError(
            "无法读取服务返回的模型列表。请核对地址，或手动填写模型名称。"
        ) from None


def _problem(error):
    if isinstance(error, dict):
        code = error.get("code") or error.get("type")
        if code in ("context_length_exceeded", "input_too_large"):
            return _status(413)
        if code in ("invalid_api_key", "authentication_error", "permission_denied"):
            return _status(401)
        if code in ("model_not_found", "unsupported_model"):
            return _status(404)
        if code in ("rate_limit_exceeded", "insufficient_quota"):
            return _status(429)
    return _status(400)


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            part["text"]
            for part in value
            if isinstance(part, dict)
            and part.get("type") in ("text", "output_text")
            and isinstance(part.get("text"), str)
        )
    return ""


def response_text(data):
    if data.get("error"):
        raise ModelError(_problem(data["error"]))
    if data.get("status") in (
        "failed",
        "incomplete",
        "cancelled",
        "in_progress",
        "queued",
    ):
        raise ModelError(_INCOMPLETE)
    if "choices" in data:
        choice = data["choices"][0]
        if choice.get("finish_reason") not in (None, "stop"):
            raise ModelError(_INCOMPLETE)
        return _text(choice["message"].get("content"))
    return _text(data.get("output_text")) or "".join(
        _text(item.get("content"))
        for item in data.get("output", [])
        if item.get("type") == "message"
        and item.get("role", "assistant") == "assistant"
    )


def _events(raw: str):
    lines = []
    event = ""
    for line in raw.splitlines() + [""]:
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            lines.append(line[5:].lstrip())
        elif not line and lines:
            yield event, "\n".join(lines)
            lines = []
            event = ""


def read_text(raw: bytes) -> str:
    try:
        value = raw.decode("utf-8-sig").strip()
        if value.startswith("{"):
            result = response_text(json.loads(value))
        else:
            chunks = []
            final = ""
            done = False
            for event, body in _events(value):
                if body == "[DONE]":
                    done = True
                    break
                packet = json.loads(body)
                kind = packet.get("type") or event
                if packet.get("error") or kind in ("error", "response.failed"):
                    raise ModelError(
                        _problem(
                            packet.get("error")
                            or packet.get("response", {}).get("error")
                        )
                    )
                if kind in ("response.incomplete", "response.cancelled"):
                    raise ModelError(_INCOMPLETE)
                if kind == "response.output_text.delta":
                    chunks.append(_text(packet.get("delta")))
                if kind == "response.output_text.done" and not chunks:
                    final = _text(packet.get("text"))
                if kind == "response.completed":
                    final = response_text(packet.get("response", packet)) or final
                    done = True
                for choice in packet.get("choices", []):
                    if choice.get("index", 0) != 0:
                        continue
                    chunks.append(_text(choice.get("delta", {}).get("content")))
                    finish = choice.get("finish_reason")
                    if finish is not None:
                        if finish != "stop":
                            raise ModelError(_INCOMPLETE)
                        done = True
            result = final or "".join(chunks)
            if not done and result:
                raise ModelError(_INCOMPLETE)
        if not result.strip():
            raise ModelError("未收到可用文本，请检查接口类型和模型名称。")
        return result.strip()
    except (
        ValueError,
        AttributeError,
        KeyError,
        IndexError,
        TypeError,
        RecursionError,
    ):
        raise ModelError("服务返回的格式无法识别，请核对接口类型。") from None


def payload(item: service.Connection, prompt: str, *, testing: bool):
    data = {"model": item.model, "stream": item.stream}
    instruction = "Reply only with OK." if testing else _INSTRUCTIONS
    if item.protocol == "responses":
        data.update(
            store=False,
            instructions=instruction,
            input=[
                {"role": "user", "content": [{"type": "input_text", "text": prompt}]}
            ],
        )
        if testing and item.provider == "openai":
            data["max_output_tokens"] = 256
    else:
        data["messages"] = [
            {"role": "system", "content": instruction},
            {"role": "user", "content": prompt},
        ]
        if testing and item.provider == "deepseek":
            data.update(max_tokens=16, thinking={"type": "disabled"})
    return data


def request(
    item: service.Connection, prompt: str, *, testing=False, transport=None
) -> str:
    run = check_active()
    if run and not testing and transport is None:
        return asyncio.run(_request_job(run, item, prompt))
    deadline = 45 if testing else 360
    try:
        key = item.open_key()
    except (UnicodeError, OSError, ValueError):
        raise ModelError("无法用当前账户解锁密钥，请重新填写。") from None
    started = time.monotonic()
    try:
        with (
            httpx.Client(
                follow_redirects=False,
                trust_env=False,
                transport=transport,
                timeout=httpx.Timeout(deadline, connect=15),
            ) as client,
            client.stream(
                "POST",
                item.url,
                headers={
                    "Authorization": "Bearer " + key,
                    "Accept": "text/event-stream"
                    if item.stream
                    else "application/json",
                },
                json=payload(item, prompt, testing=testing),
            ) as reply,
        ):
            if not reply.is_success:
                if reply.status_code in (400, 422):
                    error = bytearray()
                    for part in reply.iter_bytes():
                        if len(error) + len(part) > 16384:
                            break
                        error.extend(part)
                    try:
                        reason = _problem(json.loads(error).get("error"))
                    except (ValueError, TypeError, AttributeError, RecursionError):
                        reason = _status(reply.status_code)
                    raise ModelError(reason)
                raise ModelError(_status(reply.status_code))
            content = bytearray()
            for part in reply.iter_bytes():
                if time.monotonic() - started > deadline:
                    raise ModelError(_status(408))
                if len(part) + len(content) > _MAX_RESPONSE:
                    raise ModelError("返回数据超过安全读取上限，请缩短输出。")
                content.extend(part)
        text = read_text(bytes(content))
        if key in text:
            raise ModelError("响应含有敏感信息，已停止处理。")
        service.mark_verified(item)
        return text
    except httpx.TimeoutException:
        raise ModelError(_status(408)) from None
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        raise ModelError("连接失败。请核对服务地址、网络和证书，未自动重试。") from None


_ENV_OUTPUT = """
本次为纯文本 API，没有文件工具。必须通过以下方式交付前述任务中的两个文件。
只返回一个 JSON 对象，包含 environment_plan（符合上述 EnvironmentPlan 的对象）
和 dockerfile（完整 Dockerfile 字符串，按 JSON 转义换行）。不要执行命令或声称已写文件。
由工作台在本地核验和保存，缺少文件信息时在方案里标明风险。
"""


def _environment(text: str, workspace: Path) -> str:
    try:
        data = extract_json_object(text)
        plan = EnvironmentPlan.model_validate(data["environment_plan"])
        dockerfile = data["dockerfile"]
        if (
            not isinstance(dockerfile, str)
            or len(dockerfile) > 131072
            or "\0" in dockerfile
            or re.findall(r"(?im)^[ \t]*FROM[ \t]+([^\s]+)", dockerfile)
            != [plan.base_image]
        ):
            raise ValueError()
    except (ValueError, KeyError, DshAgentError, TypeError, RecursionError):
        raise ModelError(
            "环境方案或 Dockerfile 与基础镜像不匹配。未构建或运行，请核对模型输出。"
        ) from None
    path = workspace / "Dockerfile"
    if workspace.name != "environment" or path.resolve() != path.absolute():
        raise ModelError("环境目录无效，未保存模型返回的文件。")
    path.write_text(dockerfile.rstrip() + "\n", encoding="utf-8", newline="\n")
    return plan.model_dump_json()


def runner(item: service.Connection):
    def execute(prompt: str, workspace: Path, session_id: str):
        check_active()
        service.checked(item.revision)
        # Workspaces and repository paths are useful locally only.
        text = prompt.replace(str(workspace), ".")
        for root in (config.PROJECT_ROOT, Path.home()):
            text = text.replace(str(root), "[local]").replace(
                str(root).replace("\\", "\\\\"), "[local]"
            )
        if session_id.startswith("env-plan-") and workspace.name == "environment":
            return _environment(request(item, text + _ENV_OUTPUT), workspace)
        return request(item, text)

    execute.label = item.label
    execute.revision = item.revision
    return execute


async def _request_job(run, item, prompt):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    with run.job.gate:
        run.check()
        run.cancel = lambda: loop.call_soon_threadsafe(task.cancel)
    try:
        key = item.open_key()
        data = payload(item, prompt, testing=False)
        if prompt.startswith("DATA_INVESTIGATION"):
            data[
                "max_output_tokens" if item.protocol == "responses" else "max_tokens"
            ] = 1500
        started = loop.time()
        deadline = started + 360
        progress = started + 300
        body = bytearray()
        pending = b""
        seen = set()
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(None, connect=15),
        ) as client:
            async with asyncio.timeout_at(deadline) as clock:
                clock.reschedule(progress)
                with run.job.gate:
                    run.check()
                    if run.job.state.get("consent"):
                        if run.job.state["consent"] != item.revision:
                            raise ModelError("模型服务已变化，请确认新的服务。")
                        used = run.job.state.get("model_calls", 0)
                        if used >= 24:
                            raise ModelError("本次任务已达到模型调用上限。")
                        run.job.update(model_calls=used+1)
                    run.remote = True
                async with client.stream(
                    "POST",
                    item.url,
                    json=data,
                    headers={
                        "Authorization": "Bearer " + key,
                        "Accept": "text/event-stream"
                        if item.stream
                        else "application/json",
                    },
                ) as reply:
                    if not reply.is_success:
                        raise ModelError(_status(reply.status_code))
                    streaming = "text/event-stream" in reply.headers.get(
                        "content-type", ""
                    )
                    async for part in reply.aiter_bytes():
                        run.check()
                        body.extend(part)
                        if len(body) > _MAX_RESPONSE:
                            raise ModelError("模型回复过长。")
                        if streaming:
                            pending += part
                            advanced = False
                            while b"\n" in pending:
                                line, pending = pending.split(b"\n", 1)
                                if line.startswith(b"data:") and line not in seen:
                                    seen.add(line)
                                    advanced |= (
                                        bool(line[5:].strip())
                                        and b"heartbeat" not in line
                                    )
                        else:
                            advanced = bool(part.strip())
                        if advanced:
                            clock.reschedule(min(deadline, loop.time() + 90))
        run.check()
        text = read_text(bytes(body))
        if key in text:
            raise ModelError("响应含有敏感信息。")
        with run.job.gate:
            run.check()
            run.remote = False
        return text
    except asyncio.CancelledError:
        raise HumanReviewCancelled("任务已停止") from None
    except (TimeoutError, httpx.TimeoutException):
        raise ModelError("等待模型回复超时，已发送的请求可能计费。") from None
    except (httpx.HTTPError, ValueError, OSError):
        raise ModelError("服务连接中断，未自动重试。") from None
    finally:
        with run.job.gate:
            run.cancel = None
