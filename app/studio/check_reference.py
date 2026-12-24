"""Repeat the printed four cases and cross-check optional team modules."""

from __future__ import annotations

import argparse
import csv
import platform
from pathlib import Path
from tempfile import mkdtemp

from app.config import ARTIFACTS_DIR

from . import quartet
from .jobs import Jobs, save_json
from .team import capacity


def independent(points, metric):
    # Closed form normal equations using sums, independent of statistics.linear_regression.
    x, y = zip(*points)
    n = len(x)
    xx = n * sum(a * a for a in x) - sum(x) ** 2
    yy = n * sum(b * b for b in y) - sum(y) ** 2
    xy = n * sum(a * b for a, b in points) - sum(x) * sum(y)
    return xy / xx if metric == "slope" else xy**2 / (xx * yy)


def wait(job, status):
    with job.gate:
        if not job.gate.wait_for(
            lambda: job.state["status"] in {status, "error"}, timeout=10
        ):
            raise TimeoutError("等待本地任务超时")
        if job.state["status"] == "error" and status != "error":
            raise RuntimeError(job.state["error"])
        return job.snapshot()


def run(root, *, repeats=3):
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(dir=root, prefix="check-"))
    jobs = Jobs(folder)
    rows = []
    for key in quartet.SERIES:
        for metric in ("slope", "r2"):
            for repeat in range(1, repeats + 1):
                job = jobs.start("quartet", quartet.TITLE, quartet.start)
                s = wait(job, "waiting")
                if metric == "r2":
                    job.decide(
                        {
                            "action": "revise",
                            "prompt": s["prompt"]["id"],
                            "value": "r2/0.1",
                        }
                    )
                    s = wait(job, "waiting")
                job.decide(
                    {"action": "approve", "prompt": s["prompt"]["id"], "value": key}
                )
                s = wait(job, "finished")
                result = s["result"]
                value = result["observations"][0]["value"]
                target = 0.5 if metric == "slope" else 0.667
                with (job.workspace / "reproduction/points.csv").open(
                    encoding="utf-8"
                ) as out:
                    reader = csv.reader(out)
                    next(reader)
                    points = [(float(x), float(y)) for x, y in reader]
                ref = independent(points, metric)
                expected = (
                    "reproduced"
                    if abs(ref - target) <= target * 0.001
                    else "not_reproduced"
                )
                ok = (
                    points == list(zip(*quartet.SERIES[key]))
                    and abs(value - ref) < 1e-10
                    and s["plan"]["selected_experiment_id"] == key
                    and result["verdict"]["status"] == expected
                    and expected == result["status"]
                    and result["verdict"]["comparisons"][0]["target"]["paper_value"]
                    == target
                    and bool(s.get("verified_by_team")) == capacity()["metrics"]
                )
                rows.append(
                    {
                        "id": job.directory.name,
                        "series": key,
                        "metric": metric,
                        "round": repeat,
                        "expected": expected,
                        "observed": value,
                        "target": target,
                        "independent": ref,
                        "correct": ok,
                        "verdict": result["status"],
                        "team": bool(s.get("verified_by_team")),
                    }
                )
    summary = {
        "paper": quartet.PAPER,
        "calculation": "CPU · Python statistics",
        "python": platform.python_version(),
        "tolerance": 0.001,
        "rows": rows,
        "correct": sum(r["correct"] for r in rows),
    }
    save_json(folder / "reference.json", summary)
    print(
        f"{folder} · {summary['correct']}/{len(rows)} · metrics={capacity()['metrics']}"
    )
    if summary["correct"] != len(rows):
        raise SystemExit(1)
    return folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ARTIFACTS_DIR / "reference")
    run(parser.parse_args().output)
