"""One Studio connection, scoped to this installation and the current user."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import re
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from app import config

from ...jobs import Conflict, save_json

PRESETS = {
    "deepseek": ("DeepSeek", "https://api.deepseek.com", "deepseek-flash", "chat"),
    "openai": ("OpenAI", "https://api.openai.com/v1", "gpt-5.4-mini", "responses"),
    "custom": ("自定义服务", "", "", "responses"),
}
SUFFIX = {"responses": "/responses", "chat": "/chat/completions"}
LOCK = threading.RLock()


def endpoint(address: str, protocol: str) -> str:
    """Accept a base URL or a complete resource URL without duplicating /v1."""
    try:
        parsed = urlsplit(address.strip().rstrip("/"))
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        raise ValueError("请检查服务地址和端口。") from None
    if not host or not re.fullmatch(r"[A-Za-z0-9_.-]+|::1", host) or port == 0:
        raise ValueError("请填写服务商提供的完整 API 地址。")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("请使用 HTTPS 地址。HTTP 仅限本机连接。")
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(c in address for c in "\\?#\r\n\t")
        or not re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", parsed.path)
        or {"..", "."}.intersection(parsed.path.split("/"))
    ):
        raise ValueError("地址中不能包含密钥、账号、查询参数或特殊路径。")
    path = parsed.path
    for kind, suffix in SUFFIX.items():
        if path.endswith(suffix):
            if protocol != kind:
                raise ValueError("完整地址与接口类型不一致，请检查地址结尾。")
            path = path[: -len(suffix)]
            break
    else:
        if not path:
            path = "/v1"
    netloc = "[" + host + "]" if host == "::1" else host
    if port and (parsed.scheme, port) not in {("https", 443), ("http", 80)}:
        netloc += f":{port}"
    return f"{parsed.scheme}://{netloc}{path}"


@dataclass(frozen=True)
class Connection:
    provider: str
    base: str
    model: str
    protocol: str
    stream: bool
    revision: str
    protected: bytes = field(repr=False)

    @property
    def url(self):
        return self.base + SUFFIX[self.protocol]

    @property
    def label(self) -> str:
        name = (
            PRESETS[self.provider][0]
            if self.provider != "custom"
            else urlsplit(self.base).netloc
        )
        return f"{name} · {self.model}"

    def public(self):
        return {
            "provider": self.provider,
            "address": self.base if urlsplit(self.base).path else self.url,
            "protocol": self.protocol,
            "model": self.model,
            "stream": self.stream,
            "revision": self.revision,
            "label": self.label,
        }

    def open_key(self):
        return unseal(self.protected, self.provider, self.base).decode("ascii")


class _Blob(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _dpapi(value: bytes, provider: str, base: str, *, decrypt: bool) -> bytes:
    # Never use LOCAL_MACHINE or send plaintext through a process command line.
    src = ctypes.create_string_buffer(value)
    binding = ctypes.create_string_buffer(f"Paper2Run/{provider}/{base}".encode())
    source = _Blob(len(value), ctypes.addressof(src))
    entropy = _Blob(len(binding.raw), ctypes.addressof(binding))
    out = _Blob()
    crypt = ctypes.windll.crypt32
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    try:
        if not fn(
            ctypes.byref(source),
            None,
            ctypes.byref(entropy),
            None,
            None,
            1,
            ctypes.byref(out),
        ):
            raise ValueError("当前 Windows 账户无法访问已保护的密钥，请重新填写。")
        return ctypes.string_at(out.data, out.length)
    finally:
        ctypes.memset(src, 0, len(src))
        if out.data:
            ctypes.memset(out.data, 0, out.length)
            ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.data))


def seal(value: bytes, provider: str, base: str) -> bytes:
    return _dpapi(value, provider, base, decrypt=False) if os.name == "nt" else value


def unseal(value: bytes, provider: str, base: str) -> bytes:
    return _dpapi(value, provider, base, decrypt=True) if os.name == "nt" else value


def _path() -> Path:
    from ..model import _root

    identity = str(config.PROJECT_ROOT.resolve()).casefold().encode()
    return _root() / ("api-" + hashlib.sha256(identity).hexdigest()[:20] + ".json")


_session: Connection | None = None
_verified = ""


def valid_model(value) -> bool:
    return (
        isinstance(value, str)
        and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:+@-]{0,159}", value))
        and not re.search(r"(?i)(^|/)(sk-|ghp_|github_pat_)[\w-]{8,}", value)
    )


def _settings(data, *, listing=False):
    if not isinstance(data, dict):
        raise ValueError("模型服务设置格式无效。")  # noqa: TRY004 - invalid HTTP input
    provider = data.get("provider")
    if not isinstance(provider, str) or provider not in PRESETS:
        raise ValueError("请选择模型服务。")
    _, official, default, mode = PRESETS[provider]
    model = "" if listing else data.get("model", default)
    if not listing and (not isinstance(model, str) or not valid_model(model.strip())):
        raise ValueError("请选择可用模型或填写服务商提供的模型名称。")
    protocol = data.get("protocol", mode)
    if (
        not isinstance(protocol, str)
        or protocol not in SUFFIX
        or (provider == "deepseek" and protocol != "chat")
    ):
        raise ValueError("请选择支持的接口类型。")
    address = data.get("address", "")
    stream = data.get("stream", protocol == "responses")
    if not isinstance(address, str) or len(address) > 512 or type(stream) is not bool:
        raise ValueError("请检查地址和返回方式。")
    if (
        official
        and address
        and address.strip().rstrip("/") not in (official, official + SUFFIX[protocol])
    ):
        raise ValueError(
            "此地址与官方服务不匹配，请选择「自定义地址」并填写对应的密钥。"
        )
    base = official or endpoint(address, protocol)
    if re.search(
        r"(?i)(?:^|/)(?:sk-|ghp_|github_pat_)[\w-]{8,}", base + "/" + model.strip()
    ):
        raise ValueError("请只在密钥栏填写服务密钥。")
    return (provider, base, model.strip(), protocol, stream)


def current() -> Connection | None:
    with LOCK:
        if os.name != "nt":
            return _session
        path = _path()
        try:
            if not path.exists():
                return None
            if path.resolve() != path or path.stat().st_size > 32768:
                raise ValueError()
            data = json.loads(path.read_bytes())
            info = _settings(data)
            rev = data["revision"]
            if not isinstance(rev, str) or not re.fullmatch(r"[a-f0-9]{32}", rev):
                raise ValueError()
            return Connection(
                *info, rev, base64.b64decode(data["protected"], validate=True)
            )
        except (OSError, KeyError, ValueError, TypeError, RecursionError):
            raise ValueError("本机的模型设置无法读取，请重新配置。") from None


def checked(revision) -> Connection:
    item = current()
    if not item or item.revision != revision:
        raise Conflict("模型设置已改变，请刷新后重新确认。")
    return item


def _prepare(data: dict, *, listing=False) -> Connection:
    fields = _settings(data, listing=listing)
    provider, base, *_ = fields
    secret = data.get("key", "")
    if not isinstance(secret, str):
        raise ValueError("请检查密钥格式。")  # noqa: TRY004 - invalid HTTP input
    secret = secret.strip()
    with LOCK:
        try:
            old = current()
        except ValueError:
            if not secret:
                raise
            old = None
        if data.get("revision", "") != (old.revision if old else ""):
            raise Conflict("模型设置已改变，请刷新后重新保存。")
        if secret:
            if not re.fullmatch(r"[!-~]{6,4096}", secret):
                raise ValueError(
                    "密钥格式无效。请粘贴完整密钥，去掉空格或 Bearer 前缀。"
                )
            if secret in base or secret in fields[2]:
                raise ValueError("密钥只能放在密钥栏。")
            protected = seal(secret.encode("ascii"), provider, base)
        elif old and (old.provider, old.base) == (provider, base):
            protected = old.protected
        else:
            raise ValueError("请为这个服务地址填写密钥。")
        return Connection(*fields, secrets.token_hex(16), protected)


def for_listing(data: dict) -> Connection:
    return _prepare(data, listing=True)


def save(data: dict) -> Connection:
    global _session
    with LOCK:
        item = _prepare(data)
        if os.name == "nt":
            path = _path()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.resolve() != path or path.with_suffix(
                ".tmp"
            ).resolve() != path.with_suffix(".tmp"):
                raise ValueError("本机应用目录不可用，请检查用户目录。")
            save_json(
                path,
                {
                    **item.public(),
                    "protected": base64.b64encode(item.protected).decode("ascii"),
                },
            )
        else:
            _session = item
        return item


def forget(revision):
    global _session
    with LOCK:
        checked(revision)
        if os.name == "nt":
            _path().unlink()
        else:
            _session = None


def verified(item: Connection) -> bool:
    return item.revision == _verified


def mark_verified(item: Connection):
    global _verified
    _verified = item.revision


def invalidate(item: Connection):
    global _verified
    if _verified == item.revision:
        _verified = ""
