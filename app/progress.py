"""Live CLI progress reporting and durable run logging."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TextIO
import sys

ProgressCallback = Callable[[str, str], None]


class ProgressReporter:
    """Print concise progress lines and persist the same run record to disk."""

    def __init__(self, *, stream: TextIO | None = None) -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._log_path: Path | None = None
        self._pending: list[tuple[str, str, str]] = []

    @property
    def log_path(self) -> Path | None:
        """Return the attached log path, if a workspace has been bound."""
        return self._log_path

    def bind_log(self, path: Path) -> None:
        """Attach a workspace log and flush messages emitted before it existed."""
        resolved = Path(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self._log_path = resolved

        pending = self._pending
        self._pending = []
        for timestamp, stage, message in pending:
            self._append_log(resolved, timestamp, stage, message)

    def report(self, stage: str, message: str) -> None:
        """Show one progress line in the terminal and append it to the log."""
        now = datetime.now().astimezone()
        print(
            f"[{now.strftime('%H:%M:%S')}] [{stage}] {message}",
            file=self._stream,
            flush=True,
        )
        self._store(now, stage, message)

    def record(self, stage: str, message: str) -> None:
        """Append one detail to the log without writing it to the terminal."""
        now = datetime.now().astimezone()
        self._store(now, stage, message)

    def _store(
        self,
        now: datetime,
        stage: str,
        message: str,
    ) -> None:
        timestamp = now.isoformat(timespec="seconds")
        if self._log_path is None:
            self._pending.append((timestamp, stage, message))
            return
        self._append_log(self._log_path, timestamp, stage, message)

    @staticmethod
    def _append_log(
        path: Path,
        timestamp: str,
        stage: str,
        message: str,
    ) -> None:
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"{timestamp} INFO [{stage}] {message}\n")