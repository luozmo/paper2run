"""Local, same-origin API and packaged web assets. No public network listener."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pymupdf
from pydantic import ValidationError

from app.config import ARTIFACTS_DIR

from . import papers, recovery, team
from .evaluation.cases import CASES
from .jobs import Conflict, Jobs, public
from .provision.manager import Setup
from .provision.model_support import compat, service
from .restore import Restore
from .series import Series, eligible

WEB = Path(__file__).parent / "web"
MAX_PDF = 32 * 1024 * 1024
MAX_JSON = 5 * 1024 * 1024
FILES = {
    "cover": "cover.png",
    "paper": "paper.pdf",
    "markdown": "workspace/report/report.md",
    "word": "workspace/report/report.docx",
}


def outputs(job):
    from .data_inputs import checksum
    from .repository import task_file

    known = {}
    for key, path in FILES.items():
        file = job.directory / path
        if file.is_file() and file.resolve() == file.absolute():
            known[key] = file
    if "word" in known or "markdown" in known:
        try:
            receipt = json.loads(task_file(job, "report", "reader.json").read_bytes())
            for key in ("word", "markdown"):
                if key in known and checksum(known[key]) != receipt[known[key].name]:
                    known.pop(key)
        except (OSError, ValueError, KeyError, TypeError):
            known.pop("word", None)
            known.pop("markdown", None)
    return known


def import_record(job, body):
    try:
        papers.review_file(job, body)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False)
        location = ".".join(map(str, errors[0]["loc"]))
        raise ValueError(f"文件与项目格式不一致，请核对字段 {location}。") from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("请使用 UTF-8 编码的有效 JSON 文件。") from None


def save_dataset(job, prompt_id, data, filename=""):
    with job.gate:
        prompt = job.state.get("prompt")
        if (
            not prompt
            or prompt["id"] != prompt_id
            or "recheck" not in prompt["actions"]
        ):
            raise Conflict("数据准备步骤已结束。")
        request = job.state.get("execution", {}).get("dataset")
        check = job.state["execution"]["data_check"]
        if check.get("state") in {"missing", "restricted"}:
            from .catalog import unpack
            from .input_scan import local_file
            from .data_inputs import validate_file
            import zipfile
            import tempfile

            names = check.get("files", [])
            if not filename or not names:
                raise ValueError("请提供实验所需的数据文件。")
            try:
                contents = (
                    unpack(data)
                    if filename.lower().endswith(".zip")
                    else {filename.casefold(): data}
                )
            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                raise ValueError("压缩包无法读取。") from exc
            receipt = json.loads(
                (job.workspace / "planning/input-review.json").read_bytes()
            )
            paths = receipt["missing"]
            targets = {}
            for path in paths:
                matches = [
                    v
                    for k, v in contents.items()
                    if k == path.casefold() or k.endswith("/" + path.casefold())
                ]
                if (
                    not matches
                    and sum(Path(p).name == Path(path).name for p in paths) == 1
                ):
                    matches = [
                        v
                        for k, v in contents.items()
                        if k.split("/")[-1] == Path(path).name.casefold()
                    ]
                if len(matches) > 1:
                    raise ValueError("有多份同名文件，请核对数据版本。")
                if matches:
                    target = local_file(job.workspace, "provided/" + path)
                    if not target or target.exists():
                        raise Conflict("已有文件已保留，请仅补充缺少的材料。")
                    targets[target] = matches[0]
            if not targets:
                raise ValueError("没有匹配的文件，请核对文件名。")
            with tempfile.TemporaryDirectory(dir=job.workspace) as temp:
                pending = {}
                for index, (target, content) in enumerate(targets.items()):
                    item = Path(temp) / str(index)
                    item.write_bytes(content)
                    validate_file(item)
                    pending[target] = item
                for target, item in pending.items():
                    target.parent.mkdir(exist_ok=True, parents=True)
                    item.rename(target)
            job.update(provided_data={"count": len(targets)})
            return
        if (
            check.get("state") != "single"
            or not request
            or request.get("source_url")
            or request.get("expected_files")
        ):
            raise ValueError("此操作仅适用于一个本地数据文件。")
        root = (job.workspace / "dataset").resolve()
        dest = (job.workspace / request["target_relative_path"]).resolve()
        if (
            root.parent != job.workspace.resolve()
            or dest.parent != root
            or not dest.name
        ):
            raise ValueError("请核对实验规格中的数据路径。")
        checksum = hashlib.sha256(data).hexdigest()
        if request.get("expected_sha256") and checksum != request["expected_sha256"]:
            raise ValueError("文件校验值与计划不匹配，请核对数据版本。")
        root.mkdir(exist_ok=True)
        if dest.exists() or not data:
            raise Conflict("目标位置已有数据，已保留原文件。")
        temp = root / (".incoming-" + prompt_id)
        temp.write_bytes(data)
        temp.replace(dest)
        job.update(provided_data={"bytes": len(data), "sha256": checksum})


class Studio(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(
        self,
        port=8765,
        *,
        root=ARTIFACTS_DIR / "studio",
        evaluation=ARTIFACTS_DIR / "evaluation",
    ):
        super().__init__(("127.0.0.1", port), Handler)
        root.mkdir(parents=True, exist_ok=True)
        self._lease = (root / ".studio.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self._lease.seek(0)
                msvcrt.locking(self._lease.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.server_close()
            raise RuntimeError(
                "此目录的工作台已经在运行。请使用原窗口，或先关闭原服务。"
            ) from None
        self.jobs = Jobs(root)
        self.series = Series(self.jobs)
        self.restore = Restore(self.jobs)
        self.evaluation = evaluation
        self.setup = Setup(self.jobs.root)
        self.authorities = {
            f"{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")
        }

    def server_close(self):
        super().server_close()
        if hasattr(self, "_lease"):
            self._lease.close()

    def benchmark(self):
        path = self.evaluation / "summary.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


class Handler(BaseHTTPRequestHandler):
    server: Studio
    server_version = "Paper2Run"
    sys_version = ""
    timeout = 20

    def log_message(self, *args):
        pass

    def send_bytes(self, data, content_type, code=200, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        if filename:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{filename}"'
            )
        self.end_headers()
        self.wfile.write(data)

    def respond(self, value, code=200):
        self.send_bytes(
            json.dumps(value, allow_nan=False, ensure_ascii=False).encode(),
            "application/json; charset=utf-8",
            code,
        )

    def body(self, limit):
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= limit or "Transfer-Encoding" in self.headers:
            raise ValueError("文件为空或超过大小限制。")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ValueError("文件传输不完整。")
        return raw

    def request_check(self):
        host = self.headers.get("Host", "")
        if host not in self.server.authorities:
            return False
        # A link opened from another application is a navigation to the public shell.
        if (
            self.command == "GET"
            and urlsplit(self.path).path in {"/", "/index.html"}
            and self.headers.get("Sec-Fetch-Mode") == "navigate"
            and self.headers.get("Sec-Fetch-Dest") == "document"
        ):
            return True
        return (
            self.headers.get("Origin", "http://" + host) == "http://" + host
            and self.headers.get("Sec-Fetch-Site", "none") in {"same-origin", "none"}
            and (self.command == "GET" or self.headers.get("X-Paper2Run") == "studio")
        )

    def do_GET(self):
        try:
            if not self.request_check():
                return self.respond({"error": "仅允许本机同源操作。"}, 403)
            path = urlsplit(self.path).path
            if self.command == "POST":
                return self.post(path)
            jobs = self.server.jobs
            if path == "/api/home":
                rows = [j for j in jobs.list() if j["source"] != "quartet"]
                for entry in rows:
                    job = jobs.jobs[entry["id"]]
                    if eligible(job.state) and (
                        batches := self.server.series.list(job)
                    ):
                        entry["series"] = batches[0]
                        entry["updated"] = max(entry["updated"], batches[0]["updated"])
                rows.sort(key=lambda item: item["updated"], reverse=True)
                return self.respond(
                    {
                        "jobs": rows,
                        "capacity": team.capacity(),
                        "samples": [
                            {
                                "id": c.id,
                                "title": c.title,
                                "experiment": c.experiment,
                                "available": c.pdf(self.server.evaluation).is_file(),
                                "repo_cached": c.archive(
                                    self.server.evaluation
                                ).is_file(),
                            }
                            for c in CASES
                            if c.id in ("ndp", "bert")
                        ],
                    }
                )
            if path in {"/api/setup", "/api/setup/check"}:
                return self.respond(
                    self.server.setup.view(refresh=path.endswith("check"))
                )
            preview = re.fullmatch(r"/api/papers/([a-z0-9_-]+)", path)
            if preview:
                paper = self.server.evaluation / "papers" / (preview[1] + ".pdf")
                cache = self.server.evaluation / "covers" / (preview[1] + ".png")
                if not cache.is_file() or cache.stat().st_mtime < paper.stat().st_mtime:
                    cache.parent.mkdir(exist_ok=True)
                    with pymupdf.open(paper) as pdf:
                        scale = 190 / pdf[0].rect.width
                        pdf[0].get_pixmap(matrix=pymupdf.Matrix(scale, scale)).save(
                            cache
                        )
                return self.send_bytes(cache.read_bytes(), "image/png")
            batch = re.fullmatch(
                r"/api/jobs/([0-9a-f]{16})/series/([0-9a-f]{16})(?:/(csv|report))?",
                path,
            )
            if batch:
                job = jobs.jobs[batch[1]]
                if batch[3]:
                    data, media, name = self.server.series.file(job, batch[2], batch[3])
                    return self.send_bytes(data, media, filename=name)
                return self.respond(self.server.series.detail(job, batch[2]))
            download = re.fullmatch(r"/api/jobs/([0-9a-f]{16})/export/(report|data)", path)
            if download:
                from .result_export import export
                data, media, name = export(jobs.jobs[download[1]],download[2])
                return self.send_bytes(data, media, filename=name)
            artifact = re.fullmatch(r"/api/jobs/([0-9a-f]{16})/results/([0-9a-f]{32})/(\d{1,6})/(\d{1,3})", path)
            if artifact:
                from .findings import attachment
                data, media, name = attachment(jobs.jobs[artifact[1]], artifact[2], int(artifact[3]),int(artifact[4]))
                return self.send_bytes(data, media, filename=name)
            match = re.fullmatch(r"/api/jobs/([0-9a-f]{16})(?:/files/([\w-]+))?", path)
            if match:
                job = jobs.jobs[match[1]]
                snapshot = job.snapshot()
                files = outputs(job)
                if not match[2]:
                    if problem := recovery.view(snapshot, job):
                        snapshot["recovery"] = problem
                    if eligible(snapshot):
                        snapshot["series"] = self.server.series.list(job)
                    from .reader import display

                    from .queueing import view
                    return self.respond({**display(snapshot), "queue": view(snapshot, job), "files": list(files)})
                if match[2] == "diagnostics":
                    return self.send_bytes(
                        recovery.export(job),
                        "application/json",
                        filename="diagnostics.json",
                    )
                file = files[match[2]]
                name = None if match[2] == "cover" else match[2] + file.suffix
                return self.send_bytes(
                    file.read_bytes(),
                    mimetypes.guess_type(file)[0] or "application/octet-stream",
                    filename=name,
                )
            asset = path[1:] or "index.html"
            if re.fullmatch(r"[\w-]+\.(css|js|html|svg|png|woff2)", asset):
                media = {
                    ".js": "text/javascript",
                    ".svg": "image/svg+xml",
                    ".css": "text/css",
                    ".html": "text/html",
                }
                file = WEB / asset
                return self.send_bytes(
                    file.read_bytes(),
                    media.get(file.suffix, mimetypes.guess_type(file)[0]),
                )
            raise KeyError()
        except (KeyError, FileNotFoundError):
            self.respond({"error": "没有找到这份记录。"}, 404)
        except Conflict as exc:
            self.respond({"error": str(exc)}, 409)
        except (ValueError, RecursionError) as exc:
            self.respond({"error": public(exc)}, 400)
        except (ConnectionError, TimeoutError):
            return
        except OSError:
            self.respond({"error": "本地读写失败，请检查可用空间和目录权限。"}, 500)

    do_POST = do_GET

    def post(self, path):
        jobs = self.server.jobs
        if path in {"/api/restore/choose", "/api/restore/apply"}:
            data = json.loads(self.body(1024))
            if not isinstance(data, dict):
                raise ValueError("无效的任务选择。")
            if path.endswith("choose"):
                if data:
                    raise ValueError("请通过系统窗口选择旧工作台目录。")
                return self.respond(self.server.restore.choose())
            if set(data) != {"ticket"}:
                raise ValueError("请从已核对的任务中选择。")
            return self.respond(self.server.restore.apply(data["ticket"]))
        if path in {
            "/api/setup/model/list",
            "/api/setup/model/save",
            "/api/setup/model/test",
            "/api/setup/model/forget",
        }:
            data = json.loads(self.body(12288))
            if not isinstance(data, dict):
                raise ValueError("模型设置无效。")
            setup = self.server.setup
            with setup.lock:
                if setup.last.get("running"):
                    raise Conflict("请在当前设置操作结束后再试。")
                if path.endswith("/list"):
                    if data.get("confirm") is not True:
                        raise Conflict("请先确认要向该地址获取模型列表。")
                    item = service.for_listing(data)
                elif path.endswith("/test"):
                    if data.get("confirm") is not True:
                        raise Conflict("请先确认联网测试可能产生费用。")
                    item = service.checked(data.get("revision"))
                else:
                    setup.ticket = None
                    if path.endswith("/save"):
                        service.save(data)
                    else:
                        service.forget(data.get("revision"))
                    setup.current = {}
                    return self.respond({"ok": True})
            if path.endswith("/list"):
                try:
                    return self.respond(
                        {"ok": True, "models": compat.list_models(item)}
                    )
                except compat.ModelError as exc:
                    return self.respond({"ok": False, "message": str(exc)})
            try:
                compat.request(item, compat.TEST_PROMPT, testing=True)
            except compat.ModelError as exc:
                with setup.lock:
                    service.invalidate(item)
                    setup.current = {}
                return self.respond({"ok": False, "message": str(exc)})
            with setup.lock:
                service.checked(item.revision)
                setup.current = {}
            return self.respond({"ok": True})
        batch = re.fullmatch(
            r"/api/jobs/([0-9a-f]{16})/series/(prepare|start|pause)", path
        )
        if batch:
            job = jobs.jobs[batch[1]]
            data = json.loads(self.body(1024))
            if not isinstance(data, dict):
                raise ValueError("请求无效。")
            key = data.get("batch", "")
            if not isinstance(key, str) or (
                key and not re.fullmatch("[0-9a-f]{16}", key)
            ):
                raise ValueError("实验编号无效。")
            if batch[2] == "prepare":
                result = self.server.series.prepare(job, key)
            elif batch[2] == "start":
                result = self.server.series.start(job, key, data.get("ticket"))
            else:
                result = self.server.series.pause(job, key)
            return self.respond(result)
        if path == "/api/setup/package":
            if "Transfer-Encoding" in self.headers:
                raise ValueError("安装包大小未知。")
            return self.respond(
                self.server.setup.add_package(
                    self.rfile,
                    int(self.headers.get("Content-Length", 0)),
                    self.headers.get("X-Paper2Run-Volume"),
                )
            )
        if path == "/api/setup/storage":
            selection = json.loads(self.body(1024))
            if not isinstance(selection, dict) or "drives" not in selection:
                raise ValueError("请核对所选位置。")
            return self.respond(self.server.setup.preferences(selection["drives"]))
        if path in {"/api/setup/prepare", "/api/setup/confirm"}:
            request = json.loads(self.body(4096))
            if not isinstance(request, dict):
                raise ValueError("请求无效。")
            if path.endswith("prepare"):
                return self.respond(self.server.setup.prepare(request.get("action")))
            return self.respond(
                self.server.setup.confirm(request.get("action"), request.get("ticket"))
            )
        elif path in {"/api/jobs/pdf", "/api/jobs/dsh"}:
            dsh = path.endswith("dsh")
            if dsh and not team.capacity()["dsh"]:
                raise ValueError("请先在设置中连接模型服务。")
            body = self.body(MAX_PDF)
            if b"%PDF-" not in body[:1024]:
                raise ValueError("文件不是有效的 PDF。")
            root = self.server.evaluation
            job = jobs.start(
                "dsh" if dsh else "pdf",
                "读取论文",
                lambda j: papers.analyze(j, body, dsh=dsh, evaluation=root),
            )
        elif path == "/api/jobs/import":
            data = self.body(MAX_JSON)
            job = jobs.start("import", "读取记录", lambda j: import_record(j, data))
        elif item := re.fullmatch(
            r"/api/jobs/([0-9a-f]{16})/dataset/([0-9a-f]{32})", path
        ):
            job = jobs.jobs[item[1]]
            from urllib.parse import unquote

            save_dataset(
                job,
                item[2],
                self.body(64 * 1024 * 1024),
                unquote(self.headers.get("X-Data-Name", "")),
            )
        elif path.startswith("/api/sample/"):
            key = path.rsplit("/", 1)[1]
            if not re.fullmatch("[a-z0-9_-]+", key):
                raise KeyError()
            case = next((c for c in CASES if c.id == key), None)
            if not case:
                raise KeyError()
            root = self.server.evaluation
            job = jobs.start(
                "pdf",
                case.title,
                lambda j: papers.example(j, case, root),
            )
        else:
            match = re.fullmatch(
                r"/api/jobs/([0-9a-f]{16})/(stop|decide|restart|resume|queue)", path
            )
            if not match:
                raise KeyError()
            job = jobs.jobs[match[1]]
            if match[2] == "queue":
                from .queueing import command
                command(jobs, job, self.server.setup, json.loads(self.body(65536)))
            elif match[2] == "resume":
                request = json.loads(self.body(1024))
                if not isinstance(request, dict):
                    raise ValueError("请求无效。")
                root = self.server.evaluation
                setup = self.server.setup
                if request.get("trial") is True or job.state.get("trial"):
                    from . import ndp_trial

                    if not ndp_trial.eligible(job.state):
                        raise ValueError("此任务不支持固定示例试跑。")
                    resume = ndp_trial.resume
                else:
                    resume = papers.resume
                jobs.resume(
                    job,
                    request.get("version"),
                    lambda j: resume(j, root, setup),
                    start_experiment=request.get("start_experiment") is True
                    and job.state["checkpoint"] == "execution",
                )
            elif match[2] == "restart":
                source = job.state["source"]
                root = self.server.evaluation
                if source in {"pdf", "dsh"}:
                    original = outputs(job)["paper"]
                    job = jobs.start(
                        source,
                        job.state["title"],
                        lambda j: papers.analyze(
                            j,
                            original.read_bytes(),
                            dsh=source == "dsh",
                            evaluation=root,
                        ),
                    )
                elif source == "import":
                    original = job.workspace / "import.json"
                    if original.resolve() != original.absolute():
                        raise ValueError("导入文件位置异常。")
                    job = jobs.start(
                        "import",
                        "读取记录",
                        lambda j: import_record(j, original.read_bytes()),
                    )
                else:
                    raise KeyError()
            elif match[2] == "decide":
                decision = json.loads(self.body(64 * 1024))
                if not isinstance(decision, dict):
                    raise ValueError("提交内容无效。")
                job.decide(decision)
            else:
                body = json.loads(self.body(1024))
                if not isinstance(body, dict) or not body.get("run_id"):
                    raise ValueError("请刷新后停止任务。")
                stopped = job.stop(body["run_id"])
                return self.respond(
                    {
                        k: stopped[k]
                        for k in ("id", "version", "status", "run_id", "remote_pending")
                    }
                )
        return self.respond({"id": job.directory.name})
