"""Public documents and downloads for an offline experiment sandbox."""

import hashlib
import errno
import re
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx

from .repair import public_read
from .dataset_storage import DatasetStore, StorageBlocked, disk_error, room

# No user credentials, arbitrary hosts, private network or automatic redirects.
_ORIGINS = {
    "api.github.com",
    "raw.githubusercontent.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "zenodo.org",
    "archive.ics.uci.edu",
    "snap.stanford.edu",
    "huggingface.co",
    "datasets-server.huggingface.co",
    "cdn-lfs.huggingface.co",
    "cas-bridge.xethub.hf.co",
    "data.dgl.ai",
    "pypi.org",
    "files.pythonhosted.org",
    "www.openml.org",
    "openml.org",
    "storage.googleapis.com",
    "drive.google.com",
    "drive.usercontent.google.com",
    "api.crossref.org",
}


def _check(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc not in _ORIGINS
        or len(url) > 4096
        or "\\" in url
        or any(c.isspace() for c in url)
    ):
        raise ValueError("该地址不在支持的公开来源中，请查找公开镜像。")
    return url


def _github_content(url):
    """Resolve the same public repository, ref and path through GitHub's file API."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.query not in ("", "raw=true") or parsed.fragment:
        return None
    path = parsed.path
    if parsed.netloc == "cdn.jsdelivr.net":
        match = re.fullmatch(r"/gh/([\w.-]+/[\w.-]+)@([\w.-]+)/(.+)", path)
    elif parsed.netloc in {"raw.githubusercontent.com", "github.com"}:
        _check(url)
        prefix = r"(?:blob|raw)/" if parsed.netloc == "github.com" else ""
        match = re.fullmatch(r"/([\w.-]+/[\w.-]+)/" + prefix + r"(?:refs/heads/)?([\w.-]+)/(.+)", path)
    else:
        return None
    if not match or any(p in {"", ".", ".."} for p in path.split("/")[1:]):
        return None
    repo, ref, filename = match.groups()
    if ref == "refs" or re.search(r"(?i)%2e|%5c|%2f", filename):
        return None
    return (_check(f"https://api.github.com/repos/{repo}/contents/{filename}?ref={ref}"),
            f"https://cdn.jsdelivr.net/gh/{repo}@{ref}/{filename}")


def http_reason(exc):
    response = exc.response
    detail = f"{exc.request.url.host} HTTP {response.status_code}"
    if response.status_code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
        detail += "（接口剩余请求为零）"
    return detail


def fetch(action, root, check):
    url = action.get("url")
    alternative = _github_content(url) if isinstance(url, str) and not action.get("search") else None
    if not alternative:
        return _download(action, root, check)
    api, mirror = alternative
    urls = [(api,True)]
    if urlsplit(url).netloc == "raw.githubusercontent.com":
        urls.insert(0,(url,False))
    urls.append((mirror,False))
    attempts = []
    for index,(source, raw_api) in enumerate(urls):
        check()
        try:
            return _download({**action,"url":source},root,check,raw_api,mirror)
        except httpx.TransportError as exc:
            attempts.append(f"{urlsplit(source).hostname} {type(exc).__name__}")
            if index == len(urls)-1:
                exc.source_attempts = attempts
                raise
        except httpx.HTTPStatusError as exc:
            attempts.append(http_reason(exc))
            if index == len(urls)-1 or exc.response.status_code not in (404,408,500,502,503,504):
                exc.source_attempts = attempts
                raise


def _download(action, root, check, raw_api=False, mirror=None):
    store = root if isinstance(root, DatasetStore) else None
    excluded = set()
    while True:
        check()
        try:
            return _fetch(action, store.root if store else root, check, store, excluded, raw_api, mirror)
        except OSError as exc:
            if not action.get("save") or not disk_error(exc):
                raise
            if not store:
                raise StorageBlocked(
                    "无法写入实验数据，请检查磁盘空间和写入权限。"
                ) from exc
            excluded.add(store.root)
            store.select(1, check, excluded)


def _fetch(action, root, check, store, excluded, raw_api, mirror):
    query = action.get("search")
    url = (
        "https://api.github.com/search/repositories?per_page=4&q="
        + quote(query, safe="")
        if query
        else action["url"]
    )
    match = re.fullmatch(r"https://github.com/([\w.-]+/[\w.-]+)/issues/(\d+)/?", url)
    if match:
        url = f"https://api.github.com/repos/{match[1]}/issues/{match[2]}/comments"
    name = action.get("save")
    if name and urlsplit(url).netloc == "drive.google.com":
        parsed = urlsplit(_check(url))
        link = re.match(r"/file/d/([\w-]+)", parsed.path)
        ident = link[1] if link else parse_qs(parsed.query).get("id", [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{10,160}", ident):
            url = (
                "https://drive.usercontent.google.com/download?export=download&confirm=t&id="
                + ident
            )
    if name and (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", name)
        or Path(name).is_reserved()
        or name.endswith(".")
    ):
        raise ValueError("请指定简单文件名。")
    if name and (root / name).exists():
        raise ValueError("文件名已占用，请检查已有文件或换名。")
    with httpx.Client(
        trust_env=False, timeout=15, headers={"Accept-Encoding": "identity"}
    ) as client:
        for _ in range(5):
            check()
            headers = {"Accept":"application/vnd.github.raw+json"} if raw_api else {}
            source = url if url == mirror and mirror else _check(url)
            with client.stream("GET", source, headers=headers) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["location"])
                    client.cookies.clear()
                    continue
                response.raise_for_status()
                if raw_api and "application/json" in response.headers.get("content-type", ""):
                    raise ValueError("仓库只返回了文件说明，未取得文件内容。")
                if not name:
                    data = bytearray()
                    for chunk in response.iter_bytes(65536):
                        check()
                        data.extend(chunk)
                        if len(data) >= 512000:
                            break
                    text = data.decode("utf8", "replace")
                    if not raw_api and "api.github.com" in url and ("comments" in url or query):
                        import json

                        doc = json.loads(text)
                        text = (
                            "\n".join(row["body"] for row in doc)
                            if isinstance(doc, list)
                            else str(
                                [
                                    (r["full_name"], r.get("description"))
                                    for r in doc["items"]
                                ]
                            )
                        )
                    start = max(0, int(action.get("offset", 0)))
                    return public_read(text[start : start + 6000])
                length = int(response.headers.get("content-length", 0))
                if "text/html" in response.headers.get("content-type", ""):
                    raise ValueError("来源返回了网页，请检查下载地址。")
                if store:
                    store.select(length, check, excluded)
                    root = store.root
                available = room(root)
                if max(1, length) > available:
                    raise OSError(errno.ENOSPC, "Insufficient space")
                digest = hashlib.sha256()
                size = 0
                with tempfile.TemporaryDirectory(dir=root) as tmp:
                    path = Path(tmp) / "part"
                    with path.open("xb") as out:
                        for chunk in response.iter_bytes(256 * 1024):
                            check()
                            size += len(chunk)
                            if size > available or room(root) < len(chunk):
                                raise OSError(errno.ENOSPC, "Insufficient space")
                            digest.update(chunk)
                            out.write(chunk)
                    if not size or (
                        action.get("sha256") and action["sha256"] != digest.hexdigest()
                    ):
                        raise ValueError("文件为空或校验失败。")
                    check()
                    path.rename(root / name)
                return {"file": name, "bytes": size, "sha256": digest.hexdigest()}
    raise ValueError("公开来源重定向过多。")
