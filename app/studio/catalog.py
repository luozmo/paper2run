"""Public, credential-free discovery and bounded preparation of tabular datasets."""

import csv
import hashlib
import io
import json
import re
import shutil
import tempfile
import zipfile
import uuid
from pathlib import Path

import httpx

from .input_scan import local_file
from .jobs import check_active

ORIGIN = "https://archive.ics.uci.edu"
LIMIT = 64 * 1024**2


class Unavailable(ValueError):
    pass


def fetch(route, limit):
    from .public_search import download
    if check_active():
        return download(ORIGIN + route, limit)
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=12) as client:
        for attempt in range(2):
            try:
                with client.stream("GET", ORIGIN + route) as reply:
                    if reply.status_code in (401, 403):
                        raise Unavailable("数据站点要求访问权限，请先在官方页面申请。")
                    if reply.status_code in (429, 503):
                        raise Unavailable("公开目录暂时繁忙，请稍后重新核对。")
                    reply.raise_for_status()
                    if int(reply.headers.get("content-length", 0)) > limit:
                        raise Unavailable(
                            "数据超过自动准备的容量限制，请先确认下载规模。"
                        )
                    content = bytearray()
                    for chunk in reply.iter_bytes(65536):
                        content.extend(chunk)
                        if len(content) > limit:
                            raise Unavailable("数据超过自动准备的容量限制。")
                    return bytes(content)
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt:
                    raise


def normalize(name):
    return re.sub(r"[\W_]+", "", name.casefold())


def lookup(name):
    query = normalize(name)
    entries = json.loads(fetch("/api/datasets/list", 2000000))["data"]
    matches = [x for x in entries if normalize(x["name"]) == query]
    if not matches:
        raise Unavailable("公开目录中未找到同名数据。请核对名称或提供已获准的材料。")
    if len(matches) != 1:
        raise Unavailable("存在多个同名版本，需核对论文引用和数据划分。")
    key = int(matches[0]["id"])
    doc = json.loads(fetch(f"/api/dataset?id={key}", 2000000))["data"]
    if doc["uci_id"] != key or normalize(doc["name"]) != query:
        raise Unavailable("目录和发布页的身份不一致。")
    page = doc["repository_url"]
    if not re.fullmatch(
        re.escape(ORIGIN) + f"/dataset/{key}/" + r"[a-zA-Z0-9_+.%~-]+", page
    ):
        raise Unavailable("无法核实官方发布页。")
    return doc


def license_for(doc):
    page = fetch(doc["repository_url"][len(ORIGIN) :], 4000000).decode()
    block = re.search(r">License</h[1-6]>(.{0,2000}?)</div>", page, re.S)
    if not block or not re.search(
        r"https://creativecommons.org/(?:licenses/by/4\.0|publicdomain/zero/1\.0)/",
        block[1],
    ):
        raise Unavailable("尚未核实公开许可，请查看官方发布页。")
    if re.search(
        r"login required|request access|sign in to download|accept the terms",
        page,
        re.I,
    ):
        raise Unavailable("需要先向数据提供方申请访问权限。")
    return "CC BY 4.0" if "/licenses/by/" in block[1] else "CC0 1.0"


def verify_table(content, doc, columns):
    variables = doc["variables"]
    fields = [item["name"] for item in variables]
    if (
        not fields
        or not set(columns).issubset(fields)
        or not set(doc.get("target_col") or []).intersection(fields)
    ):
        raise Unavailable("字段或标注与实验需求不一致。")
    reader = csv.reader(
        io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True
    )
    if next(reader, []) != fields:
        raise Unavailable("表头与发布方记录不一致。")
    count = 0
    for row in reader:
        if not row:
            continue
        if len(row) != len(fields) or any(
            not row[fields.index(t)].strip() for t in doc["target_col"]
        ):
            raise Unavailable("表格缺列或缺少标注。")
        count += 1
    if not count or count != doc["num_instances"]:
        raise Unavailable("样本数量与发布方记录不一致。")


def obtain(review, workspace, expected):
    key = hashlib.sha256(
        json.dumps(
            [
                review.name,
                review.missing,
                review.reads.expected_columns,
                expected,
                review.reads.documented,
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    root = local_file(workspace, "verified/" + key)
    if not root:
        raise Unavailable("无法安全保存数据。")
    if root.exists():
        if any(not local_file(root, f) for f in ("receipt.json", "table.csv")):
            raise Unavailable("缓存位置异常。")
        info = json.loads((root / "receipt.json").read_bytes())
        content = (root / "table.csv").read_bytes()
        if hashlib.sha256(content).hexdigest() != info["sha256"]:
            root.rename(root.with_name(root.name + "-invalid-" + uuid.uuid4().hex))
            return obtain(review, workspace, expected)
        return content, info
    try:
        doc = lookup(review.name)
    except (Unavailable, httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        if isinstance(exc, Unavailable) and "未找到同名" not in str(exc):
            raise
        from .public_search import discover
        return discover(review, workspace, expected, uci_missing=isinstance(exc, Unavailable))
    review.url = doc["repository_url"]
    edition = doc.get("last_updated")
    doi = doc.get("dataset_doi")
    if not edition or not doi:
        raise Unavailable("缺少版本信息，无法确认数据来源。")
    if review.reads.versions and review.reads.versions != {edition}:
        from .public_search import discover
        return discover(review, workspace, expected, uci_missing=False)
    evidence = " ".join(review.reads.documented)
    cited = re.findall(r"10\.24432/[a-zA-Z0-9]+", evidence)
    if cited and any(value.casefold() != doi.casefold() for value in cited):
        raise Unavailable("数据引用与公开目录不一致。")
    if review.reads.explicit_splits or re.search(
        r"(?i)pre.processed|predefined split|train.test split|划分|预处理结果", evidence
    ):
        raise Unavailable("公开表格无法确认所需的预处理或训练测试划分。")
    if (
        len(review.missing) != 1
        or review.hashes
        or not review.missing[0].endswith(".csv")
    ):
        raise Unavailable("已找到官方条目，需要核对具体文件组合和划分。")
    columns = review.reads.expected_columns.get(review.missing[0], [])
    facts = evidence.casefold()
    fields = [var["name"] for var in doc.get("variables", [])]
    matches = [field for field in fields if field.casefold() in facts]
    if (
        len(matches) == len(fields)
        and len(fields) >= 2
        and re.search(r"\b" + str(doc["num_instances"]) + r"\b", facts)
    ):
        columns = fields
    if not (columns or cited or expected):
        raise Unavailable("同名数据尚缺少字段或版本依据，请核对官方条目。")
    license_name = license_for(doc)
    route = f"/static/public/{doc['uci_id']}/data.csv"
    if doc.get("data_url") != ORIGIN + route:
        raise Unavailable("发布方未提供可直接核验的表格。")
    if shutil.disk_usage(workspace).free < 2 * LIMIT:
        raise Unavailable("磁盘空间不足，请释放空间后重新核对。")
    try:
        content = fetch(route, LIMIT)
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        if not expected:
            raise Unavailable("下载中断，缺少可核实的同版本备份。请重新核对。") from exc
        page = fetch(review.url[len(ORIGIN) :], 4000000).decode()
        archive = re.search(
            r'href="(/static/public/' + str(doc["uci_id"]) + r'/[\w.+-]+\.zip)"', page
        )
        if not archive:
            raise Unavailable("暂时没有可用的同版本备份。") from exc
        candidates = [
            v
            for v in unpack(fetch(archive[1], LIMIT)).values()
            if hashlib.sha256(v).hexdigest() == expected.lower()
        ]
        if len(candidates) != 1:
            raise Unavailable("备份与计划中的校验值不一致。") from exc
        content = candidates[0]
    verify_table(content, doc, columns)
    digest = hashlib.sha256(content).hexdigest()
    if expected and expected.lower() != digest:
        raise Unavailable("数据校验值与计划不符。")
    info = {
        "source": review.url,
        "license": license_name,
        "version": edition,
        "doi": doi,
        "publisher": "UCI Machine Learning Repository",
        "sha256": digest,
        "authors": doc.get("creators") or [],
        "rows": doc["num_instances"],
    }
    root.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as stage:
        folder = Path(stage) / "complete"
        folder.mkdir()
        (folder / "table.csv").write_bytes(content)
        (folder / "receipt.json").write_text(json.dumps(info), encoding="utf8")
        folder.rename(root)
    return content, info


def unpack(data):
    """Only in-memory regular members. An archive cannot select a destination."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 256 or sum(x.file_size for x in entries) > LIMIT:
            raise Unavailable("压缩包内容超过限制。")
        files = {}
        for item in entries:
            if item.is_dir():
                continue
            name = item.filename
            if (
                not local_file(Path.cwd(), name)
                or "\\" in name
                or item.flag_bits & 1
                or (item.external_attr >> 16) & 0o170000 not in (0, 0o100000)
                or name.casefold() in files
            ):
                raise Unavailable("压缩包包含重复、受保护或不安全的文件。")
            files[name.casefold()] = archive.read(item)
        return files
