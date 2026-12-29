"""Verify the completed NDP benchmark and export a self-contained local report."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import re
from datetime import datetime
from pathlib import Path

from app.studio.evaluation import ndp
from app.studio.evaluation.ndp_series import (
    EPOCHS,
    MEASURE,
    PROTOCOL,
    SEEDS,
    _same,
    summary,
    validate,
)
from app.studio.jobs import JOB_ID
from scripts import run_paper as cli


def read_file(path: Path, limit: int = 1_000_000) -> bytes:
    """Never follow a path supplied by a run record or an archive link."""
    if (
        path.resolve(strict=True) != path.absolute()
        or not path.is_file()
        or path.stat().st_size > limit
    ):
        raise ValueError("实验文件缺失、路径异常或大小超出范围。")
    return path.read_bytes()


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("记录中有重复字段。")
    return value


def read_json(path: Path) -> dict:
    doc = json.loads(read_file(path).decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(doc, dict):
        raise TypeError("实验文件格式不一致。")
    return doc


def check_stdout(root: Path, seconds: float, rows=None) -> bytes:
    raw = read_file(root / "stdout.log")
    lines = raw.decode("ascii").splitlines()
    expected = ["cpu", "Loading Data", "Parameters = [28932]", "Training"]
    if rows is None:
        expected.append("Epoch 0")
    else:
        for index, row in enumerate(rows):
            expected.extend(
                [f"Epoch {index}", f"paired {index + 1} {row['default']} {row['ten']}"]
            )
    if lines[:-1] != expected or not re.fullmatch(
        r"Total time = [0-9]+(?:\.[0-9]+)?", lines[-1]
    ):
        raise ValueError("原始训练日志与逐轮记录不一致。")
    if not 0 < float(lines[-1].split()[-1]) <= seconds + 0.001:
        raise ValueError("训练用时与容器运行记录不一致。")
    return raw


def read_array(path: Path, count: int):
    raw = read_file(path, 100_000)
    values = ndp.values(path, count)
    # Only export the author's numeric NumPy array, with no arbitrary header data.
    skip = 10 if raw[6] == 1 else 12
    header = raw[skip : skip + int.from_bytes(raw[8:skip], "little")]
    if not re.fullmatch(
        rb"\{'descr': '<f[48]', 'fortran_order': False, 'shape': \("
        + str(count).encode()
        + rb",\), \} *\n",
        header,
    ) or raw != read_file(path, 100_000):
        raise ValueError("原始测试数组的格式或内容发生变化。")
    return values, raw


def _seed(folder, seed, row, version, files):
    run = read_json(folder / f"seed-{seed}" / "result.json")
    checked = validate(folder, run, seed)
    digests = checked["evidence_sha256"]
    if not version:
        del checked["evidence_sha256"]
    if not _same(checked, row):
        raise ValueError(f"种子 {seed} 的汇总、路径或原始记录校验值不一致。")
    paired = folder / checked["paired"]
    array = folder / checked["default_array"]
    raw = read_file(paired)
    result = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    epochs = result["epochs"]
    history = read_file(array, 100_000)
    root = paired.parent.parent
    stdout = read_file(root / "stdout.log")
    for path, content, name in (
        (paired, raw, "paired.json"),
        (array, history, "test_mse_history.npy"),
        (root / "stdout.log", stdout, "stdout.log"),
    ):
        if (
            not re.fullmatch(r"(?:copy-[0-9]{3}-)?" + re.escape(name), path.name)
            or hashlib.sha256(content).hexdigest() != digests[path.name]
        ):
            raise ValueError("归档文件发生变化。")
        files[f"data/{seed}-{name}"] = content
    return epochs


def _timestamp(value):
    date = datetime.fromisoformat(value)
    if date.tzinfo is None or date.isoformat(timespec="seconds") != value:
        raise ValueError("运行时间记录不完整。")
    return date


def verified_series(folder: Path):
    folder = folder.absolute()
    data = read_json(folder / "summary.json")
    manifest = read_json(folder / "manifest.json")
    version = data.get("evidence_version", 0)
    fields = {
        "started",
        "job",
        "seeds",
        "epochs",
        "commit",
        "image",
        "tag",
        "paper",
        "instrumentation_sha256",
        "protocol",
        "rows",
    }
    if version:
        fields.add("evidence_version")
    if not (
        type(version) is int
        and version in (0, 1)
        and set(manifest) == fields
        and set(data) == fields | {"completed", "default", "ten"}
        and _same(manifest, {key: data[key] for key in fields})
        and JOB_ID.fullmatch(data["job"])
        and data["tag"] == cli._build_image_tag(data["job"])
        and re.fullmatch(r"sha256:[a-f0-9]{64}", data["image"])
        and _same(data["seeds"], list(SEEDS))
        and type(data["epochs"]) is int
        and data["epochs"] == EPOCHS
        and data["paper"] == ndp.CASE.paper_url
        and data["commit"] == ndp.CASE.commit
        and data["protocol"] == PROTOCOL
        and data["instrumentation_sha256"]
        == hashlib.sha256(MEASURE.encode()).hexdigest()
        and _timestamp(data["started"]) < _timestamp(data["completed"])
        and isinstance(data["rows"], list)
        and len(data["rows"]) == len(SEEDS)
    ):
        raise ValueError("任务、镜像、评测协议或完成记录不匹配。")
    files = {}
    records = [
        _seed(folder, seed, row, version, files)
        for seed, row in zip(SEEDS, data["rows"])
    ]
    for key in ("default", "ten"):
        if not _same(data[key], summary([r[-1][key] for r in records])):
            raise ValueError("统计量未通过复核。")
    return data, records, files


def load_series(folder: Path):
    data, records, _ = verified_series(folder)
    return data, records


def _csv(records):
    stream = io.StringIO(newline="")
    out = csv.writer(stream)
    out.writerow(
        [
            "随机种子",
            "训练轮数",
            "仓库默认 MSE",
            "随机 10 点 MSE",
            "仓库默认点编号",
            "随机 10 点编号",
        ]
    )
    for seed, rows in zip(SEEDS, records):
        for item in rows:
            out.writerow(
                [
                    seed,
                    item["epoch"],
                    item["default"],
                    item["ten"],
                    " ".join(map(str, item["default_indices"])),
                    " ".join(map(str, item["ten_indices"])),
                ]
            )
    return stream.getvalue().encode("utf-8-sig")


def render(data, records, files, *, trial=None):
    """Use only validated fields and fixed relative filenames in the export."""
    report = {key: value for key, value in data.items() if key != "rows"}
    report.update(
        records=records,
        seconds=[row["seconds"] for row in data["rows"]],
        target=ndp.CASE.target,
        repository=ndp.CASE.repo_url,
        evidence_version=data.get("evidence_version", 0),
    )
    if trial:
        report["trial"] = trial
    body = json.dumps(report, ensure_ascii=True, allow_nan=False).replace(
        "<", "\\u003c"
    )
    template = Path(__file__).with_name("ndp_report.html").read_text(encoding="utf8")
    files["report.json"] = body.encode("utf8")
    files["epochs.csv"] = _csv(records)
    files["instrumentation.py"] = MEASURE.encode("utf-8")
    rows = [
        dict(
            row,
            paired=f"data/{seed}-paired.json",
            default_array=f"data/{seed}-test_mse_history.npy",
            stdout=f"data/{seed}-stdout.log",
        )
        for seed, row in zip(SEEDS, data["rows"])
    ]
    files["summary.json"] = json.dumps(
        dict(data, rows=rows), indent=2, allow_nan=False
    ).encode("utf8")
    # Standalone downloads must still work when the HTML leaves the ZIP.
    for name, media in (
        ("epochs.csv", "text/csv"),
        ("summary.json", "application/json"),
        ("instrumentation.py", "text/plain"),
    ):
        encoded = base64.b64encode(files[name]).decode("ascii")
        template = template.replace(
            f'href="{name}"', f'href="data:{media};base64,{encoded}" download="{name}"'
        )
    files["index.html"] = template.replace("/*REPORT_DATA*/null", body).encode("utf8")
    files["SHA256SUMS.txt"] = "".join(
        f"{hashlib.sha256(content).hexdigest()}  {name}\n"
        for name, content in sorted(files.items())
    ).encode("utf8")
    return report


def write_report(folder: Path, dest: Path):
    data, records, files = verified_series(folder)
    render(data, records, files)
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "data").mkdir()
    for name, content in files.items():
        (dest / name).write_bytes(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("dest", type=Path)
    opts = parser.parse_args()
    write_report(opts.folder, opts.dest)
