from __future__ import annotations

import io
import re
from pathlib import Path

from app.progress import ProgressReporter


def test_progress_buffers_early_messages_then_writes_log(
    tmp_path: Path,
) -> None:
    stream = io.StringIO()
    reporter = ProgressReporter(stream=stream)

    reporter.report("论文", "开始抽取")
    reporter.record("输入", "paper.pdf")

    log_path = tmp_path / "logs" / "cli.log"
    reporter.bind_log(log_path)
    reporter.report("完成", "流程结束")

    terminal = stream.getvalue()
    assert re.search(r"\[\d{2}:\d{2}:\d{2}\] \[论文\] 开始抽取", terminal)
    assert re.search(r"\[\d{2}:\d{2}:\d{2}\] \[完成\] 流程结束", terminal)
    assert "paper.pdf" not in terminal

    log_text = log_path.read_text(encoding="utf-8")
    assert "INFO [论文] 开始抽取" in log_text
    assert "INFO [输入] paper.pdf" in log_text
    assert "INFO [完成] 流程结束" in log_text
    assert re.search(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}",
        log_text,
    )