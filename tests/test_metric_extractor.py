from __future__ import annotations

from pathlib import Path

from app.reproduction.metrics import DefaultMetricExtractor
from app.reproduction.models import MetricTarget, RunResult


def _target(**overrides: object) -> MetricTarget:
    data: dict[str, object] = {
        "name": "mse",
        "paper_value": 0.056,
        "paper_value_text": "0.056",
        "unit": "MSE",
        "evidence": [{"locator": "Table 9", "quote": "0.056", "page": 11}],
    }
    data.update(overrides)
    return MetricTarget(**data)


def _run(tmp_path: Path, text: str) -> RunResult:
    path = tmp_path / "stdout.log"
    path.write_text(text, encoding="utf-8")
    return RunResult(status="success", exit_code=0, stdout_path=str(path))


def test_extracts_equals_notation(tmp_path: Path) -> None:
    run = _run(tmp_path, "epoch 10: loss=0.42 mse=0.056\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)

    assert observation is not None
    assert observation.name == "mse"
    assert observation.value == 0.056
    assert observation.unit == "MSE"
    assert str(observation.source.kind) == "run_log"
    assert observation.source.locator == str(tmp_path / "stdout.log")
    assert "mse=0.056" in observation.raw_text


def test_extracts_colon_notation(tmp_path: Path) -> None:
    run = _run(tmp_path, "final mse: 0.061\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.061


def test_extracts_whitespace_notation(tmp_path: Path) -> None:
    run = _run(tmp_path, "mse 0.062\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.062


def test_extracts_json_key(tmp_path: Path) -> None:
    run = _run(tmp_path, '{"loss": 0.1, "mse": 0.056}\n')
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.056


def test_extracts_quoted_json_value(tmp_path: Path) -> None:
    run = _run(tmp_path, '{"mse": "0.056"}\n')
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.056


def test_extracts_scientific_notation(tmp_path: Path) -> None:
    run = _run(tmp_path, "mse=5.6e-2\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.056


def test_extracts_negative_value(tmp_path: Path) -> None:
    run = _run(tmp_path, "mse=-0.03\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == -0.03


def test_matches_name_case_insensitively(tmp_path: Path) -> None:
    run = _run(tmp_path, "MSE=0.056\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.056


def test_extracts_multi_word_name(tmp_path: Path) -> None:
    target = _target(name="Test MSE")
    run = _run(tmp_path, "Test MSE: 0.056\n")
    observation = DefaultMetricExtractor().extract(target=target, run=run)
    assert observation is not None
    assert observation.value == 0.056


def test_ignores_similar_substrings(tmp_path: Path) -> None:
    run = _run(tmp_path, "test_mse=0.05 val_mse=0.06\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is None


def test_prefers_last_occurrence(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        "epoch 1: mse=0.9\nepoch 2: mse=0.4\nepoch 3: mse=0.056\n",
    )
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.056


def test_returns_none_without_match(tmp_path: Path) -> None:
    run = _run(tmp_path, "accuracy=0.95\n")
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is None


def test_falls_back_to_stderr(tmp_path: Path) -> None:
    path = tmp_path / "stderr.log"
    path.write_text("mse=0.056\n", encoding="utf-8")
    run = RunResult(status="success", exit_code=0, stderr_path=str(path))
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is not None
    assert observation.value == 0.056


def test_returns_none_without_output_paths(tmp_path: Path) -> None:
    run = RunResult(status="success", exit_code=0)
    observation = DefaultMetricExtractor().extract(target=_target(), run=run)
    assert observation is None
