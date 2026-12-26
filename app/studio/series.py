"""Local, resumable NDP batches. A batch never changes the original trial."""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import threading
import time
import uuid
from pathlib import Path

from .jobs import JOB_ID, Conflict, Job, Jobs, now, public, save_json

BUSY = {"running", "pausing", "publishing"}
RETRY = {"paused", "interrupted", "error"}
FILES = {
    "csv": ("epochs.csv", "text/csv; charset=utf-8"),
    "report": ("index.html", "text/html; charset=utf-8"),
    "evidence": ("evidence.zip", "application/zip"),
    "json": ("report.json", "application/json"),
}


def eligible(state: dict) -> bool:
    return (
        state.get("status") == "finished"
        and state.get("source") == "pdf"
        and state.get("sample") == "ndp"
        and state.get("trial") is True
        and bool(state.get("ndp_check"))
    )


def _folder(job: Job, *parts: str) -> Path:
    base = job.directory.resolve()
    path = base.joinpath("series", *parts)
    if path.resolve() != path or not path.is_relative_to(base / "series"):
        raise ValueError("实验目录位置异常。")
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _publish(job: Job, key: str, source: Path) -> dict:
    from .evaluation.series_evidence import publish

    # A crash during export must not replace a previously verified export.
    export = "verified-" + uuid.uuid4().hex[:16]
    dest = _folder(job, key, export)
    dest.parent.mkdir(parents=True, exist_ok=True)
    report = publish(source, job, dest)
    digests = {k: _digest(dest / name) for k, (name, _) in FILES.items()}
    return {
        "status": "completed",
        "completed": 5,
        "epoch": 30,
        "message": "已核对 5 组实验的原始记录。",
        "finished": report["completed"],
        "export": export,
        "digests": digests,
        "duration": sum(report["seconds"]),
        "summary": {k: report[k]["mean"] for k in ("ten", "default")},
    }


def attach(directory: Path, source: Path) -> str:
    """Developer-only import of a completed batch, outside the HTTP API."""
    directory = directory.resolve()
    state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    if not (
        JOB_ID.fullmatch(directory.name)
        and state["id"] == directory.name
        and eligible(state)
    ):
        raise ValueError("需要一份已完成的 NDP 单轮试跑记录。")
    job = Job(directory, state)
    source = source.resolve()
    fingerprint = _digest(source / "summary.json")
    key = fingerprint[:16]
    record = _folder(job, key, "record.json")
    if record.exists():
        previous = json.loads(record.read_text(encoding="utf-8"))
        if previous.get("source_digest") == fingerprint:
            return key
        raise FileExistsError("此实验编号已存在。")
    result = _publish(job, key, source)
    save_json(
        record,
        dict(
            id=key,
            job=directory.name,
            origin="import",
            source_digest=fingerprint,
            version=1,
            created=result["finished"],
            updated=result["finished"],
            **result,
        ),
    )
    return key


def _public(row: dict) -> dict:
    return {
        key: value
        for key, value in row.items()
        if key not in {"export", "digests", "source_digest"}
    }


class Series:
    def __init__(self, jobs: Jobs):
        self.jobs = jobs
        self.rows: dict[str, dict[str, dict]] = {}
        self.ticket: tuple | None = None
        for job in jobs.jobs.values():
            if not eligible(job.state):
                continue
            try:
                paths = list(_folder(job).glob("*/record.json"))
            except (ValueError, OSError):
                continue
            for path in paths:
                key = path.parent.name
                try:
                    if not JOB_ID.fullmatch(key) or path != _folder(
                        job, key, "record.json"
                    ):
                        continue
                    row = json.loads(path.read_text(encoding="utf-8"))
                    if (
                        row["id"] != key
                        or row["job"] != job.directory.name
                        or row["status"] not in BUSY | RETRY | {"completed"}
                        or not isinstance(row["updated"], str)
                        or not isinstance(row["version"], int)
                    ):
                        continue
                    if row["status"] in BUSY:
                        self._save(
                            job,
                            row,
                            status="interrupted",
                            message="本地服务中断。继续时会核对已完成的组，重跑未完成的一组。",
                        )
                    else:
                        self.rows.setdefault(job.directory.name, {})[key] = row
                except (OSError, ValueError, KeyError, TypeError):
                    continue

    def _save(self, job: Job, row: dict, **changes) -> dict:
        new = dict(row, **changes, updated=now(), version=row["version"] + 1)
        save_json(_folder(job, row["id"], "record.json"), new)
        self.rows.setdefault(job.directory.name, {})[row["id"]] = new
        return new

    def list(self, job: Job) -> list:
        with self.jobs.lock:
            items = self.rows.get(job.directory.name, {}).values()
            return sorted(
                (_public(row) for row in items),
                key=lambda row: (row["status"] in BUSY, row["updated"]),
                reverse=True,
            )

    def file(self, job: Job, key: str, kind: str) -> tuple[bytes, str, str]:
        name, media = FILES[kind]
        with self.jobs.lock:
            row = self.rows[job.directory.name][key]
            if row["status"] != "completed":
                raise Conflict("实验还没有完成核验。")
            folder = row["export"]
        if (
            not isinstance(folder, str)
            or not folder.startswith("verified-")
            or not JOB_ID.fullmatch(folder[9:])
        ):
            raise ValueError("报告目录无效。")
        data = _folder(job, key, folder, name).read_bytes()
        if hashlib.sha256(data).hexdigest() != row["digests"][kind]:
            raise Conflict("文件在核验后发生变化，已暂停查看和下载。")
        return data, media, f"ndp-{key}-{name}"

    def detail(self, job: Job, key: str) -> dict:
        with self.jobs.lock:
            row = self.rows[job.directory.name][key]
        result = {"batch": _public(row)}
        if row["status"] == "completed":
            result["report"] = json.loads(self.file(job, key, "json")[0])
        return result

    def _check(self, job: Job, key: str) -> dict:
        self.jobs.require_idle()
        if not eligible(job.state):
            raise Conflict("请先完成这篇示例论文的单轮试跑。")
        if key:
            row = self.rows[job.directory.name][key]
            if row["origin"] != "studio" or row["status"] not in RETRY:
                raise Conflict("这组实验当前不能继续，请刷新实验页。")
            return row
        return {}

    def prepare(self, job: Job, key: str) -> dict:
        from .evaluation.ndp_series import cli
        from .evaluation.series_evidence import verify_trial

        with self.jobs.lock:
            row = self._check(job, key)
        if not hasattr(cli, "DockerSandboxRunner"):
            raise Conflict("当前版本缺少正式实验执行器。请使用整合版工作台。")
        try:
            image = verify_trial(job)["image"]
        except (ValueError, OSError, KeyError, RuntimeError) as exc:
            raise Conflict("单轮试跑的原始材料未能通过核验，请重新试跑。") from exc
        token = secrets.token_urlsafe(24)
        with self.jobs.lock:
            if row != self._check(job, key):
                raise Conflict("记录已更新，请重新确认。")
            self.ticket = (
                token,
                time.monotonic() + 300,
                job,
                key,
                row.get("version"),
                image,
            )
        return {
            "ticket": token,
            "completed": row.get("completed", 0),
            "resume": bool(key),
        }

    def start(self, job: Job, key: str, token: str) -> dict:
        with self.jobs.lock:
            row = self._check(job, key)
            ticket = self.ticket
            if not (
                ticket
                and isinstance(token, str)
                and token == ticket[0]
                and time.monotonic() < ticket[1]
                and ticket[2:5] == (job, key, row.get("version"))
            ):
                raise Conflict("这次确认已失效，请重新核对实验。")
            self.ticket = None
            if not key:
                key = uuid.uuid4().hex[:16]
                _folder(job, key).mkdir(parents=True)
                row = {
                    "id": key,
                    "job": job.directory.name,
                    "created": now(),
                    "origin": "studio",
                    "version": 0,
                    "completed": 0,
                    "epoch": 0,
                    "results": [],
                }
            row = self._save(
                job,
                row,
                status="running",
                epoch=0,
                message="正在复核试跑记录和本机运行环境。",
            )
            self.jobs.series_owner = key
            try:
                threading.Thread(
                    target=self._worker,
                    args=(job, key, ticket[5]),
                    name="ndp-" + key,
                    daemon=True,
                ).start()
            except RuntimeError as exc:
                self.jobs.series_owner = None
                self._save(job, row, status="error", message="本地执行器暂时无法启动。")
                raise Conflict("本地执行器暂时无法启动，请稍后继续。") from exc
            return _public(row)

    def pause(self, job: Job, key: str) -> dict:
        with self.jobs.lock:
            row = self.rows[job.directory.name][key]
            if row["status"] != "running" or row["completed"] >= 4:
                raise Conflict("当前实验已进入最后一组，或暂停请求已生效。")
            return _public(self._save(job, row, status="pausing"))

    def _worker(self, job: Job, key: str, image: str) -> None:
        rows = self.rows[job.directory.name]

        def paused():
            with self.jobs.lock:
                return rows[key]["status"] == "pausing"

        def progress(item):
            with self.jobs.lock:
                row = rows[key]
                results = row["results"]
                if "seconds" in item:
                    results = [r for r in results if r["seed"] != item["seed"]]
                    results.append(
                        {k: item[k] for k in ("seed", "seconds", "default", "ten")}
                    )
                self._save(
                    job,
                    row,
                    results=results,
                    **{k: item[k] for k in ("completed", "epoch", "seed", "message")},
                )

        try:
            from .evaluation.ndp_series import execute

            raw = _folder(job, key, "raw")
            if not (raw / "summary.json").is_file():
                outcome = execute(
                    job.directory,
                    raw,
                    progress=progress,
                    should_pause=paused,
                    resume=raw.exists(),
                    expected_image=image,
                )
            else:
                outcome = "completed"
            if outcome == "paused":
                final = {
                    "status": "paused",
                    "epoch": 0,
                    "message": "已保存进度，随时可以继续。",
                }
            else:
                with self.jobs.lock:
                    self._save(
                        job,
                        rows[key],
                        status="publishing",
                        message="正在核对原始记录并生成报告。",
                    )
                final = _publish(job, key, raw)
        except Exception as exc:  # noqa: BLE001 - release the worker slot even for unexpected runner errors
            message = public(exc) if isinstance(exc, (RuntimeError, ValueError)) else ""
            final = {
                "status": "error",
                "message": message
                or "实验暂时中断。请检查本机运行环境与可用空间后继续。",
            }
        with self.jobs.lock:
            try:
                self._save(job, rows[key], **final)
            except OSError:
                rows[key] = {
                    **rows[key],
                    "status": "error",
                    "message": "保存进度失败，请检查剩余磁盘空间。",
                }
            finally:
                self.jobs.series_owner = None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从本地原始材料核验并收录历史实验")
    parser.add_argument("--job", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    print(attach(args.job, args.source))
