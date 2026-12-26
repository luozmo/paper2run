"""Verify the completed NDP benchmark and export a self-contained local report."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import shutil
from pathlib import Path

from app.studio import ndp
from app.studio.evaluation.ndp_series import EPOCHS, MEASURE, SEEDS, summary


def load_series(folder: Path):
    data = json.loads((folder / "summary.json").read_text(encoding="utf8"))
    if (
        data["seeds"] != list(SEEDS)
        or data["epochs"] != EPOCHS
        or data["commit"] != ndp.CASE.commit
        or data["instrumentation_sha256"]
        != hashlib.sha256(MEASURE.encode()).hexdigest()
        or [row["seed"] for row in data["rows"]] != list(SEEDS)
    ):
        raise ValueError("提交、运行协议或种子清单不匹配。")
    records = []
    for row in data["rows"]:
        seed = row["seed"]
        root = folder / f"seed-{seed}"
        outcome = json.loads((root / "result.json").read_text(encoding="utf8"))
        if (
            outcome.get("exit_code") != 0
            or outcome["status"] != "success"
            or outcome["device"] != "cpu"
            or not outcome["writable_copy"]
        ):
            raise ValueError("无法确认本次 CPU 运行成功。")
        paired, array = (folder / row[k] for k in ("paired", "default_array"))
        for path in (paired, array):
            if path.parent != Path(
                outcome["output_dir"]
            ) or not path.resolve().is_relative_to(root.resolve()):
                raise ValueError("结果与实验目录不匹配。")
        original = ndp.values(array, EPOCHS)
        payload = json.loads(paired.read_text(encoding="utf8"))
        epochs = payload["epochs"]
        if payload["seed"] != seed or len(epochs) != EPOCHS:
            raise ValueError("缺少训练轮次。")
        for i, item in enumerate(epochs, 1):
            a, b = item["default_indices"], item["ten_indices"]
            if not (
                item["epoch"] == i
                and item["default"] == original[i - 1]
                and math.isfinite(item["ten"])
                and item["ten"] >= 0
                and 1 <= len(a) <= 10
                and a[0] == 0
                and len(set(a)) == len(a)
                and len(b) == len(set(b)) == 10
                and all(type(x) is int and 0 <= x < 100 for x in a + b)
            ):
                raise ValueError(f"种子 {seed} 第 {i} 轮证据不一致。")
        if any(row[key] != epochs[-1][key] for key in epochs[-1]):
            raise ValueError("末轮值与汇总不一致。")
        records.append(epochs)
    for key in ("default", "ten"):
        if data[key] != summary([r[-1][key] for r in records]):
            raise ValueError("统计量未通过复核。")
    return data, records


def write_report(folder: Path, dest: Path):
    data, records = load_series(folder)
    dest.mkdir(parents=True, exist_ok=True)
    raw = dest / "data"
    raw.mkdir(exist_ok=True)
    with (dest / "epochs.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        out = csv.writer(stream)
        out.writerow(
            [
                "随机种子",
                "训练轮数",
                "仓库默认 MSE",
                "固定 10 点 MSE",
                "仓库默认点编号",
                "固定 10 点编号",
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
    for row in data["rows"]:
        seed = row["seed"]
        for name, target in (
            ("paired", "paired.json"),
            ("default_array", "test_mse_history.npy"),
        ):
            shutil.copyfile(folder / row[name], raw / f"{seed}-{target}")
    (dest / "instrumentation.py").write_text(MEASURE, encoding="utf-8", newline="\n")
    shutil.copyfile(folder / "summary.json", dest / "summary.json")
    clean = {
        k: data[k]
        for k in ("epochs", "seeds", "image", "commit", "default", "ten", "completed")
    }
    clean.update(records=records, seconds=[row["seconds"] for row in data["rows"]])
    body = json.dumps(clean, ensure_ascii=True, allow_nan=False).replace("<", "\\u003c")
    template = Path(__file__).with_name("ndp_report.html").read_text(encoding="utf8")
    (dest / "index.html").write_text(
        template.replace("/*REPORT_DATA*/null", body), encoding="utf-8"
    )
    files = sorted(
        p for p in dest.rglob("*") if p.is_file() and p.name != "SHA256SUMS.txt"
    )
    (dest / "SHA256SUMS.txt").write_text(
        "".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(dest).as_posix()}\n"
            for p in files
        ),
        encoding="utf8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("dest", type=Path)
    opts = parser.parse_args()
    write_report(opts.folder, opts.dest)
