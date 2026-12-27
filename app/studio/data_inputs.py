"""Resolve inputs for the selected execution without mutating the saved plan."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import catalog
import shutil
import tempfile
from .experiments import declared, scan_data, reuse_data
from .input_scan import Reads, inspect_inputs, local_file
from .jobs import save_json

_ACCESS = re.compile(
    r"(?i)requires? (?:an? )?(?:access request|login|registration|approval|subscription|payment)|"
    r"request access|credentialed access|must (?:apply|register|sign|accept)|"
    r"(?:需要|必须|须先|仅限).{0,12}(?:申请|登录|注册|签署|许可|付费|审批)|受限数据"
)
_URL = re.compile(r"https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9_./+~-]+)?")
_AUTHORITY = re.compile(
    r"^https://(?:www\.)?(?:physionet\.org|kaggle\.com|zenodo\.org|archive\.ics\.uci\.edu|huggingface\.co|openml\.org|doi\.org)/"
)
_VERSION = re.compile(r"(?i)\b(?:v(?:ersion)?[ ._-]?)(\d{1,4}(?:\.\d+){0,3})\b")


class InvalidData(ValueError):
    """A user-safe explanation, with no raw paths or commands."""


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_file(path: Path, *, expected=None, columns=()):
    if (
        path.resolve() != path.absolute()
        or not path.is_file()
        or path.stat().st_size == 0
    ):
        raise InvalidData("文件缺失、为空或位置异常。")
    with path.open("rb") as src:
        first = src.read(2048)
    if first.startswith(b"version https://git-lfs.github.com/spec/"):
        raise InvalidData("仓库里只有大文件的下载指针，实际数据尚未获取。")
    if first.lstrip().lower().startswith((b"<html", b"<!doctype html")):
        raise InvalidData("下载的是网页，未取得数据文件。")
    if path.suffix.lower() == ".npy" and not first.startswith(b"\x93NUMPY"):
        raise InvalidData("数组文件的格式不符合读取要求。")
    if columns:
        try:
            with path.open(encoding="utf-8-sig", newline="") as src:
                row = next(
                    csv.reader(
                        src, delimiter="\t" if path.suffix.lower() == ".tsv" else ","
                    )
                )
                if not set(columns).issubset(row):
                    raise InvalidData("表格列与实验需要的字段不符。")
        except (UnicodeError, StopIteration, csv.Error) as exc:
            raise InvalidData("表格内容无法按预期格式读取。") from exc
    digest = checksum(path)
    if expected and digest.lower() != expected.lower():
        raise InvalidData("校验值与计划不符，请核对数据版本。")
    return digest


def notes(repo, plan, reads):
    """Only local, public references for this experiment; never run a loader."""
    name = plan.dataset or ""
    lines = []
    sources = []
    for file in (
        "README.md",
        "README.rst",
        "README",
        "DATA.md",
        "data/README.md",
        "datasets/README.md",
    ):
        path = local_file(repo, file)
        if path and path.is_file() and path.stat().st_size <= 600000:
            sources.append(path.read_text(encoding="utf8", errors="replace"))
    sources.extend(reads.scripts.values())
    sources.extend(
        str(x) for x in (plan.risks or []) + (plan.requires_human_approval or [])
    )
    for source in sources:
        for line in source.splitlines():
            if len(line) > 1000:
                continue
            relevant = name and name.lower() in line.lower()
            if relevant or re.search(
                r"(?i)\b(?:data(?:set)?|training set|preprocess|prepare_data)\b|数据集",
                line,
            ):
                if relevant:
                    reads.versions.update(_VERSION.findall(line))
                if _ACCESS.search(line):
                    lines.append(line)
                reads.source_urls.update(url.rstrip(".") for url in _URL.findall(line))
                reads.documented.append(line)
    reads.versions.update(_VERSION.findall(name))
    return bool(lines)


@dataclass
class Review:
    kind: str
    label: str
    reads: Reads = field(default_factory=Reads)
    hashes: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    url: str = ""
    name: str = ""
    info: dict = field(default_factory=dict)
    overlay: Path | None = None
    admission: str = ""

    @property
    def ready(self):
        return self.kind in {
            "included",
            "measurement",
            "generated",
            "public",
            "imported",
            "supplied",
            "none",
        }

    def view(self):
        return {
            "state": self.kind,
            "admission": self.admission or ("ready" if self.ready else "blocked"),
            "label": self.label,
            "ready": self.ready,
            "count": len(self.hashes),
            "missing_count": len(self.missing),
            "source": self.url,
            "name": self.name,
            "can_upload": self.kind == "single",
            "can_import": self.kind in {"missing", "restricted"},
            "can_search": bool(
                self.name and self.kind in {"missing", "unknown", "single"}
            ),
            **self.info,
        }

    def fingerprint(self):
        return {
            "state": self.kind,
            "inputs": self.hashes,
            "configs": {
                k: hashlib.sha256(v.encode()).hexdigest()
                for k, v in self.reads.configs.items()
            },
            "source": self.info,
            "entry_files": {
                k: hashlib.sha256(v.encode("utf-8")).hexdigest()
                for k, v in self.reads.scripts.items()
            },
        }


def review(repo, workspace, plan, spec, *, resolved=None, reuse=True):
    """The actual entry and its working directory take precedence over an empty local hint."""
    mode = plan.dataset_plan
    request = spec.dataset_request
    name = plan.dataset or (request.name if request else "")
    before = getattr(getattr(spec, "pipeline", None), "before", []) or []
    reads = resolved or inspect_inputs(
        repo,
        spec.experiment_command or [],
        getattr(spec, "experiment_subdir", "."),
        spec.workdir,
        before,
    )
    restricted = notes(repo, plan, reads)
    source = mode.source_url if mode else None
    external = {u for u in reads.source_urls if _AUTHORITY.match(u)}
    if source and _AUTHORITY.match(source) and _URL.fullmatch(source):
        external.add(source)
    url = sorted(external)[0] if external else ""

    def result(kind, label, **kw):
        return Review(kind, label, reads=reads, name=name, url=url, **kw)

    if len(reads.versions) > 1:
        return result("conflict", "发现不同的数据版本说明，不能自动混用。")
    if reads.blocked:
        return result(
            "conflict",
            "实验请求了任务范围之外的数据，未启动。请核对实验所需的数据位置。",
        )
    hashes = {}
    missing = []
    names = declared(mode)
    expected = (request.expected_sha256 if request else None) or (
        mode.expected_sha256 if mode else None
    )
    if reads.paths:
        if reads.unknown:
            return result("unknown", "部分读取路径仍需核实。")
        if any(
            not any(path == n or path.endswith("/" + n) for path in reads.paths)
            for n in names
        ):
            return result(
                "conflict", "计划列出的文件与实验实际读取位置不一致，请核对版本。"
            )
        if any(path.startswith("/datasets/") for path in reads.paths):
            if not request or not all(
                path.startswith("/datasets/") for path in reads.paths
            ):
                return result("conflict", "请核实实验的多处数据挂载位置。")
            names = [path.removeprefix("/datasets/") for path in reads.paths]
            target = local_file(workspace, request.target_relative_path)
            if (
                target
                and target.is_file()
                and len(names) == 1
                and target.name == names[0]
            ):
                try:
                    hashes[names[0]] = validate_file(target, expected=expected)
                except (InvalidData, OSError):
                    return result("conflict", "数据文件未通过核验。")
                return result("supplied", "已核对任务中的数据文件。", hashes=hashes)
            if target and target.is_dir() and set(request.expected_files) == set(names):
                try:
                    hashes = {n: validate_file(target / n) for n in names}
                except (InvalidData, OSError):
                    return result("missing", "还缺少实验所需的数据。", missing=names)
                return result("supplied", "已核对任务中的配套数据。", hashes=hashes)
        for relative in reads.paths:
            if relative.startswith("/datasets/"):
                missing.append(relative)
                continue
            file = local_file(repo, relative)
            if not file or not file.is_file():
                missing.append(relative)
                continue
            try:
                hashes[relative] = validate_file(
                    file,
                    expected=expected if len(reads.paths) == 1 else None,
                    columns=reads.expected_columns.get(relative, ()),
                )
            except (OSError, InvalidData) as exc:
                return result(
                    "conflict",
                    str(exc)
                    if isinstance(exc, InvalidData)
                    else "仓库数据暂时无法读取。",
                )
        if expected and len(reads.paths) > 1:
            one = [key for key in hashes if Path(key).name in names]
            if len(one) != 1 or hashes[one[0]].lower() != expected.lower():
                return result(
                    "conflict", "一组文件与计划中的单个校验值无法对应，已保留原文件。"
                )
        if not missing and not reads.unknown:
            return result(
                "included",
                f"已核对仓库中的 {len(hashes)} 份配套数据，按实验原有位置读取。",
                hashes=hashes,
            )
    # Only infer generated data from actual operations in the chosen program.
    if (
        not reads.paths
        and not reads.unknown
        and (reads.synthetic or reads.consumed)
        and not names
    ):
        if expected:
            return result("conflict", "计划指定了校验值，不能用生成的数据替代。")
        return result("generated", "实验会在隔离环境中生成数据，无需额外下载。")
    if not request and not reads.paths and not reads.unknown:
        if not name and not mode:
            return result("none", "本次实验没有单独的数据请求。")
        if mode and mode.mode == "repository":
            return result("unknown", "尚未确认仓库中的数据读取方式。")
    if request and names and not reads.paths and not reads.unknown and not restricted:
        if request.source_url:
            return result("unknown", "正在核对公开来源与数据版本。")
        if expected and request.expected_files:
            return result("conflict", "无法将单个校验值对应到整组文件。")
        existing = local_file(workspace, request.target_relative_path)
        if existing:
            targets = (
                [existing / n for n in request.expected_files]
                if request.expected_files
                else [existing]
            )
            if all(p.is_file() for p in targets):
                try:
                    hashes = {
                        p.relative_to(workspace).as_posix(): validate_file(
                            p, expected=expected
                        )
                        for p in targets
                    }
                except (OSError, InvalidData):
                    return result("conflict", "已有文件与数据计划不符，已保留原文件。")
                return result(
                    "supplied", f"已核对任务中的 {len(hashes)} 份数据。", hashes=hashes
                )
        scan = scan_data(repo, mode)
        if scan["state"] == "found":
            try:
                hashes = {
                    f: validate_file(repo / f, expected=expected) for f in scan["files"]
                }
            except (OSError, InvalidData):
                return result("conflict", "发现了同名文件，但格式或校验不符。")
            if reuse and reuse_data(repo, workspace, plan, request):
                return review(repo, workspace, plan, spec)
            return result("conflict", "发现同名文件，无法确认是否与已有材料一致。")
        missing = names
    if restricted:
        return result(
            "restricted",
            "数据提供方要求登录、申请或同意使用条件。请先获得授权，再提供获准使用的文件。",
            missing=missing,
            hashes=hashes,
        )
    if missing:
        if (
            request
            and not reads.paths
            and len(names) == 1
            and not request.expected_files
            and not source
        ):
            return result(
                "single",
                "计划明确指定了一份文件，当前任务和仓库都未找到。",
                missing=missing,
            )
        return result(
            "missing",
            f"实验还缺 {len(missing)} 份输入，暂不能开始。",
            missing=missing,
            hashes=hashes,
        )
    return result(
        "unknown",
        "尚未确认数据来源或读取方式。请先核对可用来源，不会直接启动实验。",
        hashes=hashes,
    )


def prepare(repo, workspace, plan, spec, *, search=True, resolved=None, reuse=True, choose=None):
    check = review(repo, workspace, plan, spec, resolved=resolved, reuse=reuse)
    if check.ready or check.kind == "conflict" or check.reads.unknown:
        return check
    if any(p.startswith("/datasets/") for p in check.missing):
        return check
    expected = plan.dataset_plan.expected_sha256 if plan.dataset_plan else None
    files = {}
    if check.missing and check.reads.paths:
        for path in check.missing:
            item = local_file(workspace, "provided/" + path)
            if item and item.is_file():
                files[path] = item
        if files and len(files) != len(check.missing):
            check.missing = [p for p in check.missing if p not in files]
            check.label = f"已保存部分数据，还缺 {len(check.missing)} 份文件。"
        elif files:
            check.kind = "imported"
            check.label = "已核对补充的数据文件，实验将使用独立副本。"
    if (
        not files
        and check.name
        and check.kind not in {"restricted", "single"}
        and search
    ):
        try:
            if len(check.missing) > 1 and not expected:
                from .public_search import bundle
                files, info = bundle(check, choose)
                check.admission = "bundle"
            else:
                content, info = catalog.obtain(check, workspace, expected)
                files[check.missing[0]] = content
            check.kind = "public"
            check.info = {
                key: info[key]
                for key in ("license", "version", "doi", "rows", "authors")
                if key in info
            }
            check.info["publisher"] = info.get(
                "publisher", "GitHub" if "github.com/" in info["source"] else "Zenodo"
            )
            check.url = info["source"]
            quantity = f"{info['rows']} 条记录" if "rows" in info else f"{len(files)} 份文件"
            check.label = f"已从公开发布页获取并核对 {quantity}。使用许可为 {info['license']}。"
        except catalog.Unavailable as exc:
            check.label = str(exc)
            if "申请" in check.label:
                check.kind = "restricted"
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            catalog.httpx.HTTPError,
            csv.Error,
            catalog.zipfile.BadZipFile,
        ):
            check.label = "暂时无法核实公开来源或下载内容。请检查网络后重新核对。"
    if not check.ready:
        return check
    try:
        with tempfile.TemporaryDirectory(dir=workspace) as temp:
            stage = Path(temp) / "repo"

            def safe_copy(src, dest):
                origin = Path(src)
                if origin.resolve() != origin.absolute() or not origin.is_file():
                    raise InvalidData("仓库包含无法安全复制的文件。")
                shutil.copyfile(src, dest)

            shutil.copytree(
                repo,
                stage,
                ignore=shutil.ignore_patterns(".git", ".env", ".ssh", ".docker"),
                copy_function=safe_copy,
                symlinks=True,
            )
            if any(p.is_symlink() for p in stage.rglob("*")):
                raise InvalidData("仓库包含重定向，不能准备副本。")
            for key, item in files.items():
                dest = local_file(stage, key)
                if not dest or dest.exists():
                    raise InvalidData("数据位置冲突，已保留原文件。")
                dest.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(item, bytes):
                    dest.write_bytes(item)
                else:
                    shutil.copyfile(item, dest)
                check.hashes[key] = validate_file(
                    dest,
                    expected=expected if len(check.reads.paths) == 1 else None,
                    columns=check.reads.expected_columns.get(key, ()),
                )
            check.overlay = workspace / (
                "inputs-"
                + hashlib.sha256(
                    json.dumps(check.fingerprint(), sort_keys=True).encode()
                ).hexdigest()
            )
            if not check.overlay.exists():
                stage.rename(check.overlay)
            for key, digest in check.hashes.items():
                target = local_file(check.overlay, key)
                if not target or checksum(target) != digest:
                    raise InvalidData("运行副本的数据已变化。")
            for key, script in check.reads.scripts.items():
                target = local_file(check.overlay, key)
                if not target or target.read_text(encoding="utf-8-sig") != script:
                    raise InvalidData("运行副本的代码已变化。")
            check.missing = []
    except (OSError, InvalidData) as exc:
        check.kind = "conflict"
        check.label = (
            str(exc)
            if isinstance(exc, InvalidData)
            else "无法准备独立运行目录，请核对磁盘空间。"
        )
    return check


def record(job, review):
    save_json(
        job.workspace / "planning" / "input-review.json",
        {**review.fingerprint(), "missing": review.missing},
    )


def bind(spec, review):
    """Never edit a signed checkpoint or trust an older single-file request blindly."""
    if review.kind not in {"included", "measurement", "generated", "public", "imported"}:
        return spec
    if review.kind in {"public", "imported"} and not review.overlay:
        raise InvalidData("尚未核实运行目录。")
    updates = {"dataset_request": None}
    if "writable_copy" in type(spec).model_fields and (
        review.reads.writable or review.kind == "generated"
    ):
        updates["writable_copy"] = True
    bound = spec.model_copy(update=updates, deep=True)
    if review.overlay:
        bound.mounts[0].host_path = str(review.overlay)
    return bound
