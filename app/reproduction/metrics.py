"""Extract comparable metrics from experiment run output."""

from __future__ import annotations

import re
from pathlib import Path

from app.models import Evidence
from app.reproduction.models import MetricObservation, MetricTarget, RunResult

# A float in decimal or scientific notation, optionally signed.
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def _metric_pattern(name: str) -> re.Pattern[str]:
    """Match a standalone metric token followed by a numeric value.

    Accepts ``mse=0.056``, ``mse: 0.056``, ``mse 0.056``, JSON keys such as
    ``"mse": 0.056`` or ``"mse": "0.056"``, and multi-word names joined by
    whitespace. The token boundary prevents ``mse`` from matching inside
    ``test_mse`` or ``mse_train``.
    """
    token = re.escape(name.strip()).replace(r"\ ", r"\s+")
    return re.compile(
        rf"(?i)(?<![a-z0-9_]){token}(?![a-z0-9_])"
        rf"['\"]?\s*(?:=|:)?\s*"
        rf"['\"]?(?P<value>{_NUMBER})['\"]?"
    )


class DefaultMetricExtractor:
    """Extract one comparable metric from a run's captured output.

    Reads ``stdout_path`` first, then ``stderr_path``, and falls back to
    ``log_path`` only when neither produced text. When a metric appears more
    than once, the final occurrence wins because training logs usually report
    the last evaluated value.
    """

    def extract(
        self,
        *,
        target: MetricTarget,
        run: RunResult,
    ) -> MetricObservation | None:
        pattern = _metric_pattern(target.name)
        best: tuple[float, str, str] | None = None
        for locator, text in self._read_outputs(run):
            for match in pattern.finditer(text):
                value = float(match.group("value"))
                raw = _line_at(text, match)
                best = (value, raw, locator)
        if best is None:
            return None
        value, raw, locator = best
        return MetricObservation(
            name=target.name,
            value=value,
            unit=target.unit,
            raw_text=raw,
            source=Evidence(kind="run_log", locator=locator, quote=raw),
        )

    @staticmethod
    def _read_outputs(run: RunResult) -> list[tuple[str, str]]:
        # Prefer the raw stdout/stderr capture; only fall back to the run
        # record (log_path) when neither produced any text.
        outputs: list[tuple[str, str]] = []
        for path_str in (run.stdout_path, run.stderr_path):
            text = _try_read(path_str)
            if text:
                outputs.append((path_str, text))
        if outputs:
            return outputs
        text = _try_read(run.log_path)
        if text:
            outputs.append((run.log_path, text))
        return outputs


def _try_read(path_str: str | None) -> str | None:
    if not path_str:
        return None
    try:
        text = Path(path_str).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return text or None


def _line_at(text: str, match: re.Match[str]) -> str:
    start = text.rfind("\n", 0, match.start()) + 1
    end = text.find("\n", match.end())
    if end == -1:
        end = len(text)
    return text[start:end].strip()
