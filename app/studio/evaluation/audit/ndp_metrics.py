"""Compare a real verified NDP ZIP with the optional team's unmodified modules.

Use the integrated application's Python. This audit never runs an experiment.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import statistics
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path


def read_batch(archive: zipfile.ZipFile):
    names = set(archive.namelist())
    if (
        len(names) != len(archive.infolist())
        or sum(e.file_size for e in archive.infolist()) > 20_000_000
    ):
        raise ValueError("证据包大小或文件名异常。")
    if "SHA256SUMS.txt" not in names:
        raise ValueError("缺少文件校验清单。")
    entries = archive.read("SHA256SUMS.txt").decode("ascii").splitlines()
    digests = {
        name: digest for digest, name in (line.split("  ", 1) for line in entries)
    }
    if (
        len(digests) != len(entries)
        or set(digests) != names - {"SHA256SUMS.txt"}
        or any(
            hashlib.sha256(archive.read(name)).hexdigest() != digest
            for name, digest in digests.items()
        )
    ):
        raise ValueError("证据包和清单不一致。")
    report = json.loads(archive.read("report.json"))
    rows = list(
        csv.reader(io.StringIO(archive.read("epochs.csv").decode("utf-8-sig")))
    )[1:]
    if (
        len(rows) != 150
        or report["seeds"] != list(range(5))
        or report["epochs"] != 30
        or report["target"] != 0.0209
        or report["commit"] != "42f6a5a33364d5c8fe01d984260ee67057ffb26e"
    ):
        raise ValueError("需要 NDP 一维正弦回归的 5 × 30 轮完整数据。")
    values = {"default": [], "ten": []}
    for seed in range(5):
        pairs = json.loads(archive.read(f"data/{seed}-paired.json"))["epochs"]
        if len(pairs) != 30 or pairs != report["records"][seed]:
            raise ValueError("原始测量和报告不一致。")
        for index, pair in enumerate(pairs):
            group, epoch, default, ten, _, _ = rows[seed * 30 + index]
            if (
                (int(group), int(epoch)) != (seed, index + 1)
                or pair["epoch"] != index + 1
                or (float(default), float(ten)) != (pair["default"], pair["ten"])
            ):
                raise ValueError("CSV 和原始测量不一致。")
        for key, sample in values.items():
            sample.append(pairs[-1][key])
    return report, values


def audit(file: Path) -> dict:
    from app.reproduction.evaluation import DefaultReproductionEvaluator
    from app.reproduction.metrics import DefaultMetricExtractor

    from app.models import Evidence
    from app.reproduction import RunResult
    from app.reproduction.models import MetricObservation
    from app.studio.evaluation.ndp_trial import trial_plan

    target = trial_plan().metric
    evaluator = DefaultReproductionEvaluator()
    tolerance = evaluator.tolerance_relative
    direct = []
    with zipfile.ZipFile(file) as archive, tempfile.TemporaryDirectory() as temp:
        report, values = read_batch(archive)
        if report["target"] != target.paper_value:
            raise ValueError("论文目标值发生变化。")
        for seed in range(5):
            name = f"data/{seed}-stdout.log"
            log = Path(temp) / f"seed-{seed}.log"
            log.write_bytes(archive.read(name))
            obs = DefaultMetricExtractor().extract(
                target=target, run=RunResult(status="success", stdout_path=str(log))
            )
            verdict = evaluator.evaluate(
                targets=[target], observations=[obs] if obs else []
            )
            direct.append(
                {
                    "seed": seed,
                    "source": name,
                    "value": obs.value if obs else None,
                    "status": verdict.status,
                }
            )
    comparisons = {}
    for key, sample in values.items():
        mean = statistics.mean(sample)
        if not math.isclose(report[key]["mean"], mean, rel_tol=1e-12):
            raise ValueError("重新计算的均值与报告不符。")
        raw = f"{key} mean = {mean}"
        obs = MetricObservation(
            name=target.name,
            value=mean,
            raw_text=raw,
            source=Evidence(
                kind="run_log", locator=f"report.json /{key}/mean", quote=raw
            ),
        )
        verdict = evaluator.evaluate(targets=[target], observations=[obs])
        expected = sum(Decimal(str(v)) for v in sample) / 5
        difference = abs(expected - Decimal("0.0209"))
        within = difference <= Decimal("0.0209") * Decimal(str(tolerance))
        result = verdict.comparisons[0]
        if result.within_tolerance is not within or verdict.status != (
            "reproduced" if within else "not_reproduced"
        ):
            raise ValueError("判定器与独立区间计算不一致。")
        comparisons[key] = {
            "sample": sample,
            "mean": mean,
            "relative_error": result.relative_error,
            "within_tolerance": within,
            "team_status": verdict.status,
        }
    return {
        "scope": "NDP 1D Sines · post-run numerical comparison only",
        "job": report["job"],
        "commit": report["commit"],
        "archive_sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
        "target": target.paper_value,
        "tolerance": tolerance,
        "rule_source": "DefaultReproductionEvaluator.DEFAULT_TOLERANCE_RELATIVE",
        "unmodified_stdout": direct,
        "verified_end_of_training_means": comparisons,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    result = audit(options.evidence)
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    if options.output:
        with options.output.open("x", encoding="utf-8") as stream:
            stream.write(encoded + "\n")
    print(encoded)
