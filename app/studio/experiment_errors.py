"""Public diagnostics at the boundary between a tool, the model and the queue."""
import errno
import re

from pydantic import ValidationError

from app.dsh_agent import DshAgentError
from .jobs import public
from .repair import public_read


class InvalidProposal(ValueError):
    pass


def safe_message(text):
    text = public_read(str(text))
    text = re.sub(r"(?i)\b(?:https?://|[a-z]:[\\/]|\\\\)\S+|(?<!\w)/(?:[^/\s]+/)*[^\s]+", "[位置已隐藏]", text)
    text = re.sub(r"""(?i)["']?(?:api[_-]?key|authorization|secret|password|token|cookie)["']?\s*[:=]\s*.*""",
                  "[凭据已隐藏]", text)
    return public(" ".join(text.split()))


def validation_issue(exc):
    if isinstance(exc, DshAgentError):
        return "模型回复中没有可解析的完整 JSON 对象。"
    if not isinstance(exc, ValidationError):
        return safe_message(exc)
    messages = []
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        path = ".".join(str(k) for k in error["loc"] if re.fullmatch(r"[\w-]{1,60}", str(k))) or "方案"
        code = error["type"]
        explanation = {
            "missing": "缺少必填项", "extra_forbidden": "出现未定义的字段",
            "list_type": "需要列表", "string_type": "需要文本",
            "float_parsing": "无法解析为数字", "float_type": "需要数字",
            "int_type": "需要整数", "int_parsing": "无法解析为整数",
            "too_short": "内容不足", "string_too_short": "文本过短",
        }.get(code, safe_message(error["msg"]))
        messages.append(f"{path}（{explanation}）")
    return "方案字段未通过校验：" + "、".join(messages[:6])


def describe(exc, phase):
    if isinstance(exc, (ValidationError, DshAgentError, InvalidProposal)):
        detail = validation_issue(exc)
    elif isinstance(exc, OSError) and (exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112):
        detail = "写入时磁盘空间不足，请释放工作目录所在磁盘的空间后重试。"
    elif isinstance(exc, PermissionError):
        detail = "无法访问任务文件，请检查工作目录的读写权限。"
    elif isinstance(exc, FileNotFoundError):
        detail = "找不到所需的本地文件。"
    elif isinstance(exc, (ValueError, RuntimeError, TimeoutError)):
        detail = safe_message(exc)
    else:
        detail = ""
    if not detail:
        detail = "工作台内部处理出错，请将失败详情提供给开发者排查。"
    if phase in ("实验选择", "单项方案", "仓库核对", "环境预检"):
        detail += " 本次尚未启动训练。"
    if phase == "单项方案" and isinstance(exc, (ValidationError, DshAgentError, InvalidProposal)):
        detail += " 重试将重新生成这项方案，无需重新上传论文。"
    return dict(stage=phase, kind=type(exc).__name__, message=detail,
                diagnostic=safe_message(exc) if not isinstance(exc, (ValidationError, DshAgentError)) else validation_issue(exc))
