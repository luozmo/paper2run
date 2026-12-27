"""Public search uses fixed HTTPS origins and never forwards model credentials."""

import asyncio
import base64
import csv
import hashlib
import io
import json
import re
from urllib.parse import quote

import httpx

from .jobs import check_active
from .catalog import Unavailable, LIMIT, normalize


async def _download(url, limit, run):
    if run:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        with run.job.gate:
            run.check()
            run.cancel = lambda: loop.call_soon_threadsafe(task.cancel)
    try:
        async with (
            asyncio.timeout(12),
            httpx.AsyncClient(trust_env=False, follow_redirects=False) as client,
        ):
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes(65536):
                    check_active()
                    if len(data) + len(chunk) > limit:
                        raise Unavailable("公开资料超过本次下载限制。")
                    data.extend(chunk)
                return bytes(data)
    except asyncio.CancelledError:
        run.check()
        raise
    except TimeoutError:
        raise httpx.ReadTimeout("timeout") from None
    finally:
        if run:
            with run.job.gate:
                run.cancel = None


def download(url, limit):
    return asyncio.run(_download(url, limit, check_active()))


def search(name):
    query = quote(name, safe="")
    urls = {
        "Zenodo": "https://zenodo.org/api/records?size=3&q=" + query,
        "Crossref": "https://api.crossref.org/works?rows=3&query.title=" + query,
        "GitHub": "https://api.github.com/search/repositories?per_page=3&q=" + query,
        "Web": "https://www.ebi.ac.uk/ebisearch/ws/rest/biostudies?format=json&size=3&query="
        + query,
    }
    for source, url in urls.items():
        try:
            info = json.loads(download(url, 2000000))
            if source == "Zenodo":
                rows = info["hits"]["hits"]
            elif source == "Crossref":
                rows = info["message"]["items"]
            elif source == "GitHub":
                rows = info["items"]
            else:
                rows = info["entries"]
            if not isinstance(rows, list):
                raise ValueError()
            yield source, rows[:3]
        except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError):
            yield source, None


def bundle(review, choose=None):
    """Fetch a complete, cited release without mixing records or versions."""
    facts = " ".join(review.reads.documented).casefold()
    wanted = {path.rsplit("/", 1)[-1]: path for path in review.missing}
    if len(wanted) != len(review.missing) or review.hashes:
        raise Unavailable("缺少能够确认同一版本的完整文件组。")
    for provider, rows in search(review.name):
        if provider != "Zenodo" or not rows:
            continue
        for row in rows:
            metadata = row.get("metadata") or {}
            version = str(metadata.get("version", "")).lstrip("v")
            doi = str(metadata.get("doi") or "")
            license_id = (metadata.get("license") or {}).get("id")
            if (not doi or not version
                    or (review.reads.versions and review.reads.versions != {version})
                    or metadata.get("access_right") != "open"
                    or license_id not in {"cc-by-4.0", "cc-zero"}):
                continue
            files = {f["key"]: f for f in row.get("files", [])}
            mapping = {name: name for name in wanted}
            if doi.casefold() not in facts or not wanted.keys() <= files.keys():
                if not choose:
                    continue
                mapping = choose(metadata, list(files)[:100], list(wanted))
                if not isinstance(mapping, dict) or set(mapping) != set(wanted):
                    continue
            if (not all(isinstance(name, str) and name in files for name in mapping.values())
                    or len(set(mapping.values())) != len(wanted)):
                continue
            if sum(int(files[name]["size"]) for name in mapping.values()) > LIMIT:
                raise Unavailable("已找到配套文件，文件总量超过自动下载上限。")
            source = f"https://zenodo.org/api/records/{int(row['id'])}"
            group = {}
            for target, name in mapping.items():
                ref = files[name]
                if not re.fullmatch(r"[\w.-]+", name) or name in {".", ".."}:
                    raise Unavailable("发布文件名无法核实。")
                size = int(ref["size"])
                if not 0 < size <= LIMIT:
                    raise Unavailable("发布文件大小异常。")
                content = download(f"{source}/files/{quote(name)}/content", size)
                checksum = "md5:" + hashlib.md5(content, usedforsecurity=False).hexdigest()
                if len(content) != size or checksum != ref.get("checksum"):
                    raise Unavailable("下载文件与发布记录不一致，未使用本组数据。")
                group[wanted[target]] = content
            return group, dict(license=license_id, version=version, doi=doi,
                               publisher=provider, source=source)
    raise Unavailable(f"实验需要 {len(wanted)} 份配套数据，尚未找到能核实版本和格式的完整来源。")


def zenodo(row, review, expected):
    metadata = row["metadata"]
    if normalize(metadata["title"]) != normalize(review.name):
        return None
    record = int(row["id"])
    source = f"https://zenodo.org/records/{record}"
    review.url = source
    license_id = metadata.get("license", {}).get("id")
    if metadata.get("access_right") != "open":
        raise Unavailable("发布方要求申请访问，请前往发布页了解条件。")
    versions = review.reads.versions
    doi = metadata.get("doi", "")
    version = metadata.get("version", "").lstrip("v")
    facts = " ".join(review.reads.documented).casefold()
    if not doi or not version or (versions and versions != {version}):
        return None
    if not expected and doi.casefold() not in facts:
        return None
    if license_id not in {"cc-by-4.0", "cc-zero"} or review.reads.explicit_splits:
        return None
    files = row.get("files", [])
    if len(files) != 1 or len(review.missing) != 1 or review.hashes:
        return None
    file = files[0]
    name = file["key"]
    if not re.fullmatch(r"[\w.-]+\.csv", name) or not review.missing[0].endswith(
        ".csv"
    ):
        return None
    url = f"https://zenodo.org/api/records/{record}/files/{quote(name)}/content"
    if file["links"]["self"] != url or not 0 < file["size"] <= LIMIT:
        return None
    content = download(url, LIMIT)
    digest = hashlib.sha256(content).hexdigest()
    if len(content) != file["size"] or (expected and digest != expected.lower()):
        return None
    if (
        file.get("checksum")
        != "md5:" + hashlib.md5(content, usedforsecurity=False).hexdigest()
    ):
        return None
    table = csv.reader(io.StringIO(content.decode("utf-8-sig")), strict=True)
    header = next(table)
    if not set(review.reads.expected_columns.get(review.missing[0], [])).issubset(
        header
    ):
        return None
    rows = 0
    for line in table:
        if len(line) != len(header):
            return None
        rows += 1
    if not rows:
        return None
    return content, dict(
        source=source,
        license="CC BY 4.0" if license_id == "cc-by-4.0" else "CC0 1.0",
        version=version,
        doi=doi,
        rows=rows,
        sha256=digest,
        authors=[author["name"] for author in metadata["creators"]],
    )


def discover(review, workspace, expected, *, uci_missing):
    if not re.fullmatch(r"[\w .()-]{2,100}", review.name):
        raise Unavailable("尚未确认可用于公开检索的数据集名称。")
    unavailable = [] if uci_missing else ["UCI"]
    found = False
    for source, rows in search(review.name):
        if rows is None:
            unavailable.append(source)
            continue
        for row in rows:
            if source == "Zenodo":
                try:
                    result = zenodo(row, review, expected)
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    httpx.HTTPError,
                    StopIteration,
                ) as exc:
                    if isinstance(exc, Unavailable):
                        raise
                    continue
                if result:
                    return result
            if source == "GitHub":
                try:
                    result = project(row, review, expected)
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    httpx.HTTPError,
                    StopIteration,
                ):
                    continue
                if result:
                    return result
            found = True
    if found:
        raise Unavailable(
            "已找到公开线索，仍无法核实发布版本、许可或数据划分。已保存进度。"
        )
    if unavailable:
        raise Unavailable(
            "部分公开检索服务暂不可用。已保留核对进度，恢复连接后可继续。"
        )
    raise Unavailable("本次公开检索未找到匹配的发布记录。发布方补充资料后可继续。")


def project(row, review, expected):
    """Resolve a cited, versioned public data package to its immutable Git blob."""
    project = row["full_name"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", project) or normalize(
        row["name"]
    ) != normalize(review.name):
        return None
    if len(review.missing) != 1 or review.hashes or review.reads.explicit_splits:
        return None
    filename = review.missing[0].split("/")[-1]
    if not filename.endswith(".csv") or len(review.reads.versions) != 1:
        return None
    version = next(iter(review.reads.versions))
    evidence = " ".join(review.reads.documented).casefold()
    if re.search(
        r"pre.processed|predefined split|train.test split|划分|预处理结果", evidence
    ):
        return None
    if (row.get("license") or {}).get("spdx_id") != "CC0-1.0":
        return None
    api = "https://api.github.com/repos/" + project
    tags = json.loads(download(api + "/tags", 2000000))
    matches = [tag for tag in tags if tag["name"] in {version, "v" + version}]
    if len(matches) != 1:
        return None
    commit = matches[0]["commit"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", commit):
        return None
    meta = json.loads(download(api + "/contents/DESCRIPTION?ref=" + commit, 65536))
    description = base64.b64decode(meta["content"]).decode()
    fields = dict(re.findall(r"(?m)^(\w+): (.+)$", description))
    if (
        fields.get("Package") != review.name
        or fields.get("Version") != version
        or fields.get("License") != "CC0"
    ):
        return None
    authors = re.findall(r'family\s*=\s*"([^"]+)"', description)
    if not authors or not all(
        re.search(r"\b" + re.escape(a.casefold()) + r"\b", evidence) for a in authors
    ):
        return None
    tree = json.loads(download(api + "/git/trees/" + commit + "?recursive=1", 2000000))
    if tree.get("truncated") or tree["sha"] != commit:
        return None
    files = [
        f
        for f in tree["tree"]
        if f["path"].split("/")[-1] == filename and f["type"] == "blob"
    ]
    if len(files) != 1 or not 0 < files[0]["size"] <= LIMIT:
        return None
    blob = files[0]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", blob):
        return None
    record = json.loads(download(api + "/git/blobs/" + blob, LIMIT))
    content = base64.b64decode(record["content"])
    digest = hashlib.sha256(content).hexdigest()
    if (
        hashlib.sha1(
            b"blob " + str(len(content)).encode() + b"\0" + content,
            usedforsecurity=False,
        ).hexdigest()
        != blob
    ):
        return None
    if (
        record["sha"] != blob
        or len(content) != files[0]["size"]
        or (expected and digest != expected.lower())
    ):
        return None
    table = csv.reader(io.StringIO(content.decode("utf-8-sig")), strict=True)
    header = next(table)
    required = review.reads.expected_columns.get(review.missing[0], [])
    if not required or not set(required).issubset(header):
        return None
    rows = list(table)
    if not rows or any(len(r) != len(header) for r in rows):
        return None
    return content, dict(
        source="https://github.com/" + project + "/tree/" + commit,
        license="CC0 1.0",
        version=version,
        doi="",
        rows=len(rows),
        sha256=digest,
        authors=authors,
    )
