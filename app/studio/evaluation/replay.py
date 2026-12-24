"""Explicitly simulated log fixtures for optional second-group modules."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

# The expected observation is marked independently of the location in the log.
SAMPLES = (
    ("ndp-simple", "MSE", 0.0209, "test MSE=2.1e-2", 0.021),
    ("attention-tail", "BLEU", 28.4, "test BLEU: 27.9\ntrain BLEU: 35.1", 27.9),
    ("bert-tail", "F1", 88.5, "dev F1: 88.3\ntrain F1: 96.4", 88.3),
    ("ndp-missing", "MSE", 0.0209, "no comparable observation", None),
    ("attention-mismatch", "BLEU", 28.4, '{"BLEU": 21.2}', 21.2),
    ("bert-nosplit", "F1", 88.5, "train F1: 88.5", None),
)


def replay(project: Path, output: Path):
    """This script is run separately against a trusted team source checkout."""
    sys.path.insert(0, str(project.resolve()))
    from app.reproduction import MetricTarget, RunResult
    from app.reproduction.evaluation import DefaultReproductionEvaluator
    from app.reproduction.metrics import DefaultMetricExtractor

    output.mkdir(parents=True, exist_ok=True)
    rows = []
    tolerance = 0.05
    evaluator = DefaultReproductionEvaluator(tolerance_relative=tolerance)
    for key, name, target, text, expected in SAMPLES:
        log = output / f"{key}.txt"
        log.write_text(text + "\n", encoding="utf-8")
        goal = MetricTarget(
            name=name,
            paper_value=target,
            paper_value_text=str(target),
            evidence=[{"locator": "synthetic regression fixture"}],
        )
        obs = DefaultMetricExtractor().extract(
            target=goal, run=RunResult(status="success", stdout_path=str(log))
        )
        verdict = evaluator.evaluate(targets=[goal], observations=[obs] if obs else [])
        value = obs.value if obs else None
        expected_status = (
            "inconclusive"
            if expected is None
            else (
                "reproduced"
                if abs(expected - target) <= abs(target) * tolerance
                else "not_reproduced"
            )
        )
        rows.append(
            {
                "id": key,
                "log": log.name,
                "metric": name,
                "target": target,
                "expected": expected,
                "actual": value,
                "extracted_line": obs.raw_text if obs else None,
                "metric_correct": value == expected,
                "expected_status": expected_status,
                "actual_status": verdict.status,
                "chain_correct": verdict.status == expected_status,
            }
        )
    fingerprints = {}
    for name in ("metrics", "evaluation"):
        path = project / "app" / "reproduction" / f"{name}.py"
        fingerprints[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    result = {
        "kind": "synthetic",
        "tolerance": tolerance,
        "module_hashes": fingerprints,
        "observations_correct": sum(r["metric_correct"] for r in rows),
        "end_to_end_status_correct": sum(r["chain_correct"] for r in rows),
        "samples": rows,
    }
    (output / "summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "project", type=Path, help="Trusted checkout containing the team metrics module"
    )
    parser.add_argument(
        "--output", type=Path, default=Path("artifacts/evaluation/synthetic")
    )
    args = parser.parse_args()
    replay(args.project, args.output)
