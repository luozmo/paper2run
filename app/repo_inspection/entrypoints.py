"""Detect runnable entry points and documented run commands."""

from __future__ import annotations

import os
import re
from pathlib import Path

from app.models import Evidence, EvidenceKind, RepositoryEntryPoint
from app.repo_inspection.files import (
    line_locator,
    read_text,
    relative_locator,
)
from app.repo_inspection.manifests import SKIP_DIRECTORIES

README_NAMES = (
    "readme.md",
    "readme.rst",
    "readme.txt",
    "readme.markdown",
    "readme",
)

DEFAULT_MAX_ENTRY_POINTS = 20
DEFAULT_MAX_RUN_COMMANDS = 20

ENTRY_STEM_PATTERN = re.compile(
    r"(^|_)(train|main|run|execute|eval|evaluate|evaluation|inference|infer|"
    r"predict|finetune|fine_tune|demo|app|serve|server|launch|generate|"
    r"sample|synthesize|convert)(_|$)",
    re.IGNORECASE,
)

RUN_COMMAND_PATTERN = re.compile(
    r"^(?:[$>%]\s*)?(?:PS\s+[^>]*>\s*)?"
    r"(python[0-9.]*|pip[0-9.]*|pip3|torchrun|accelerate|deepspeed|"
    r"bash|sh|\./[\w./-]+\.sh|conda|make|docker|uv|poetry)\b",
    re.IGNORECASE,
)

_CHANGE_DIR = re.compile(r"cd\s+([\w./-]+)(?:\s*&&\s*((?:python[0-9.]*|bash|sh)\s+.+|\./[\w./-]+\.sh))?$")
_LIST_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+")
_INLINE_COMMAND = re.compile(
    r"(?:(?:run(?: with)?|usage|command|运行(?:命令)?|执行(?:命令)?)\s*[:：]?\s*)?"
    r"(?P<ticks>`{1,3})(?P<body>[^`]+)(?P=ticks)[.。]?",
    re.IGNORECASE,
)
_TRAIN_SCRIPT = re.compile(
    r"`((?:[\w-]+/)*(?:execute|train|run|main)\.py)`[^.`;]{0,100}?"
    r"\b(?:can|may|should) be used to (?:execute|run|train)\b[^.`;]{0,48}"
    r"\b(?:training|experiment|model)\b",
    re.IGNORECASE,
)

UNSAFE_COMMAND_PATTERN = re.compile(
    r"(^|\s)(sudo\s|rm\s+-|mkfs|dd\s+if=|"
    r"curl[^\n]*\|\s*(?:sh|bash)|wget[^\n]*\|\s*(?:sh|bash)|"
    r"chmod\s+777|>\s*/dev/sd)",
    re.IGNORECASE,
)

MAIN_GUARD_PATTERN = re.compile(r"__name__\s*==\s*['\"]__main__['\"]")


def find_readme(root: Path) -> Path | None:
    """Return the repository-level README when present."""

    root = Path(root)
    for name in README_NAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate

    try:
        entries = sorted(root.iterdir())
    except OSError:
        return None

    for entry in entries:
        if entry.is_file() and entry.name.lower().startswith("readme"):
            return entry

    return None


def _strip_prompt(line: str) -> str:
    stripped = line.strip()
    while stripped.startswith(("$ ", "> ", "% ")):
        stripped = stripped[2:].strip()
    return re.sub(r"^PS\s+[^>]*>\s*", "", stripped).strip()


def _command_line(line: str) -> str:
    """Only unwrap a complete code span, never a substring of a shell line."""
    text = _strip_prompt(line)
    text = _strip_prompt(_LIST_ITEM.sub("", text, count=1))
    inline = _INLINE_COMMAND.fullmatch(text)
    if inline:
        return _strip_prompt(inline["body"])
    # Only an explicitly designated training script, never arbitrary prose.
    if text.count("`") == 2 and not re.search(r"\b(?:not|never|avoid)\b|[;&|<>$]", text, re.I):
        script = _TRAIN_SCRIPT.search(text)
        if script:
            return "python " + script[1]
    return text


def extract_run_commands(
    text: str,
    *,
    max_commands: int = DEFAULT_MAX_RUN_COMMANDS,
) -> list[tuple[int, str]]:
    """Collect ``(line_number, command)`` pairs from README content.

    Destructive shell snippets are dropped instead of being reported.
    """

    commands: list[tuple[int, str]] = []
    seen: set[str] = set()

    pending_dir = None
    lines = iter(enumerate(text.splitlines(), 1))
    for number, raw in lines:
        command = _command_line(raw)
        subdir, pending_dir = pending_dir, None
        # Keep a dangling backslash as non-executable evidence so inspection
        # will not infer a bare default invocation from the script instead.
        while command.endswith("\\") and (
            RUN_COMMAND_PATTERN.match(command) or _CHANGE_DIR.fullmatch(command)
        ):
            _, continuation = next(lines, (0, ""))
            tail = continuation.strip()
            if not tail or tail.startswith(("#", "```", "~~~")):
                break
            command = command[:-1].rstrip() + " " + tail
        change = _CHANGE_DIR.fullmatch(command)
        if change:
            subdir, command = change.groups()
            if not command:
                pending_dir = subdir
                continue
        if not command or command.startswith("#") or re.match(r"(?i)^python\s+\d+\.\d+", command):
            continue
        if RUN_COMMAND_PATTERN.match(command) is None:
            continue
        if UNSAFE_COMMAND_PATTERN.search(command):
            continue
        if subdir and command.startswith(("python", "bash ", "sh ", "./")):
            command = f"cd {subdir} && {command}"
        if command in seen:
            continue

        seen.add(command)
        commands.append((number, command))

        if len(commands) >= max_commands:
            break

    return commands


SCRIPT_SKIP_DIRECTORIES = SKIP_DIRECTORIES | {
    "test",
    "tests",
    "benchmark",
    "benchmarks",
    "e2e",
    "ci",
    "thirdparty",
    "venv",
}

ENTRY_STEM_BLOCKLIST = re.compile(
    r"(^|_)(lint|check|checks|test|tests|conftest)(_|$)",
    re.IGNORECASE,
)

DEFAULT_SCRIPT_DEPTH = 2
MAX_SCRIPT_CANDIDATES = 50


def _iter_script_paths(
    root: Path, *, max_depth: int = DEFAULT_SCRIPT_DEPTH
) -> list[Path]:
    """Find shallow Python scripts whose names look like entry points."""

    root = Path(root)
    if not root.is_dir():
        return []

    base_depth = len(root.resolve().parts)
    candidates: list[Path] = []

    for current, dirnames, filenames in os.walk(root):
        current_path = Path(current)
        depth = len(current_path.resolve().parts) - base_depth

        dirnames[:] = sorted(
            name
            for name in dirnames
            if not name.startswith(".")
            and name.lower() not in SCRIPT_SKIP_DIRECTORIES
        )
        if depth >= max_depth:
            dirnames[:] = []

        for filename in sorted(filenames):
            if not filename.endswith(".py"):
                continue

            stem = filename[: -len(".py")]
            if ENTRY_STEM_PATTERN.search(stem) is None:
                continue
            if ENTRY_STEM_BLOCKLIST.search(stem) is not None:
                continue

            candidates.append(current_path / filename)
            if len(candidates) >= MAX_SCRIPT_CANDIDATES:
                return candidates

    return candidates


def find_entry_points(
    root: Path,
    *,
    documented_commands: list[tuple[int, str]] | None = None,
    readme_path: Path | None = None,
    readme_lines: list[str] | None = None,
    max_entry_points: int = DEFAULT_MAX_ENTRY_POINTS,
) -> list[RepositoryEntryPoint]:
    """Match Python scripts with the commands documented in the README."""

    root = Path(root)
    documented = documented_commands or []
    entry_points: list[RepositoryEntryPoint] = []

    for script in _iter_script_paths(root):
        if ENTRY_STEM_PATTERN.search(script.stem) is None:
            continue

        relative = relative_locator(root, script)
        text = read_text(script, max_bytes=64 * 1024) or ""
        evidence: list[Evidence] = []
        command: str | None = None
        confidence = 0.3

        for number, documented_command in documented:
            if re.search(r"(?<![\w.-])" + re.escape(script.name) + r"(?![\w.-])", documented_command):
                command = documented_command
                confidence = 0.9
                if readme_path is not None:
                    # A normalized launch can be inferred from prose or several lines.
                    # Quote only what was actually present at the cited line.
                    quote = None
                    if readme_lines and 1 <= number <= len(readme_lines):
                        quote = readme_lines[number - 1].strip()[:500]
                    evidence.append(
                        Evidence(
                            kind=EvidenceKind.REPO_FILE,
                            locator=line_locator(
                                root, readme_path, number
                            ),
                            quote=quote,
                            confidence=0.9,
                        )
                    )
                break

        if command is None and MAIN_GUARD_PATTERN.search(text):
            command = f"python {relative}"
            confidence = 0.6

        evidence.append(
            Evidence(
                kind=EvidenceKind.REPO_FILE,
                locator=relative,
                confidence=confidence,
            )
        )

        entry_points.append(
            RepositoryEntryPoint(
                path=relative,
                command=command,
                evidence=evidence,
                confidence=confidence,
            )
        )

        if len(entry_points) >= max_entry_points:
            break

    return entry_points
