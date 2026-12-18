"""Extract experiment parameters from Python source without executing it."""

from __future__ import annotations

import ast
import os
import warnings
from pathlib import Path

from app.models import Evidence, EvidenceKind, RepositoryParameter
from app.repo_inspection.files import line_locator, read_text
from app.repo_inspection.manifests import SKIP_DIRECTORIES
from app.repo_inspection.parameter_names import (
    COMPARABLE_GROUPS,
    canonical_parameter_name,
    group_of,
)

DEFAULT_MAX_SOURCE_FILES = 60
MAX_SOURCE_BYTES = 128 * 1024
SOURCE_SKIP_DIRECTORIES = SKIP_DIRECTORIES | {
    "test",
    "tests",
    "benchmark",
    "benchmarks",
    "ci",
    "e2e",
    "venv",
    ".venv",
    "thirdparty",
    "third_party",
    "build",
    "dist",
}

SOURCE_DIRECTORIES = frozenset(
    {"main", "src", "config", "configs", "scripts", "bin"}
)

OPTIMIZER_NAMES = frozenset(
    {
        "sgd",
        "adam",
        "adamw",
        "rmsprop",
        "adagrad",
        "adadelta",
        "adamax",
        "rprop",
        "lbfgs",
        "nadam",
    }
)


def collect_source_parameters(
    root: Path,
    *,
    max_files: int = DEFAULT_MAX_SOURCE_FILES,
    max_depth: int = 2,
) -> list[RepositoryParameter]:
    """Parse bounded Python files and return comparable parameter evidence."""

    root = Path(root).resolve()
    parameters: list[RepositoryParameter] = []
    seen: set[tuple[str, str | None, str]] = set()

    for path in _iter_python_files(
        root,
        max_files=max_files,
        max_depth=max_depth,
    ):
        text = read_text(path, max_bytes=MAX_SOURCE_BYTES)
        if text is None:
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(text, filename=str(path))
        except (SyntaxError, ValueError):
            continue
        visitor = _ParameterVisitor(root=root, path=path, text=text)
        visitor.visit(tree)
        for parameter in visitor.parameters:
            key = (
                parameter.name,
                parameter.value,
                parameter.source.locator,
            )
            if key in seen:
                continue
            seen.add(key)
            parameters.append(parameter)

    return parameters


def _iter_python_files(
    root: Path,
    *,
    max_files: int,
    max_depth: int,
) -> list[Path]:
    root = Path(root).resolve()
    base_depth = len(root.parts)
    files: list[Path] = []

    for current, dirnames, filenames in os.walk(root):
        current_path = Path(current)
        depth = len(current_path.resolve().parts) - base_depth
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not name.startswith(".")
            and name.lower() not in SOURCE_SKIP_DIRECTORIES
        )
        if depth >= max_depth:
            dirnames[:] = []

        for filename in sorted(filenames):
            if filename.endswith(".py"):
                files.append(current_path / filename)

    preferred = []
    for path in files:
        relative = path.relative_to(root)
        if len(relative.parts) == 1 or relative.parts[0].lower() in SOURCE_DIRECTORIES:
            preferred.append(path)
    selected = preferred or files
    selected.sort(
        key=lambda path: (
            0 if "main" in path.relative_to(root).parts else 1,
            path.as_posix(),
        )
    )
    return selected[:max_files]


class _ParameterVisitor(ast.NodeVisitor):
    def __init__(self, *, root: Path, path: Path, text: str) -> None:
        self.root = root
        self.path = path
        self.lines = text.splitlines()
        self.parameters: list[RepositoryParameter] = []

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._handle_assignment(target, node.value, node.lineno)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._handle_assignment(node.target, node.value, node.lineno)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        self._handle_argparse(node)
        self._handle_call_keywords(node)
        self._handle_seed_call(node)
        self.generic_visit(node)

    def _handle_assignment(
        self,
        target: ast.AST,
        value: ast.AST,
        line: int,
    ) -> None:
        if not isinstance(target, ast.Name):
            return
        group = group_of(target.id)
        if group not in COMPARABLE_GROUPS:
            return

        if isinstance(value, ast.Call):
            if group == "optimizer":
                optimizer = _optimizer_name(value)
                self._add(
                    group,
                    optimizer,
                    origin="call_argument",
                    line=line,
                    confidence=0.9 if optimizer else 0.7,
                )
            else:
                self._add(
                    group,
                    None,
                    origin="assignment",
                    line=line,
                    confidence=0.7,
                )
            return

        found, literal = _literal_to_text(value)
        self._add(
            group,
            literal if found else None,
            origin="assignment",
            line=line,
            confidence=0.9 if found and literal is not None else 0.7,
        )

    def _handle_argparse(self, node: ast.Call) -> None:
        if _callable_tail(node.func) != "add_argument":
            return

        names: list[str] = []
        for argument in node.args:
            if isinstance(argument, ast.Constant) and isinstance(
                argument.value, str
            ):
                names.append(argument.value)
            else:
                break
        if not names:
            return

        flags = [name for name in names if name.startswith("-")] or [names[0]]
        group = "unclassified"
        for flag in flags:
            candidate = canonical_parameter_name(flag)
            if candidate in COMPARABLE_GROUPS:
                group = candidate
                break
            if group == "unclassified":
                group = candidate

        value: str | None = None
        has_default = False
        for keyword in node.keywords:
            if keyword.arg != "default":
                continue
            has_default = True
            found, literal = _literal_to_text(keyword.value)
            if found:
                value = literal
            break

        self._add(
            group,
            value,
            origin="argparse",
            line=node.lineno,
            confidence=0.95 if has_default and value is not None else 0.8,
        )

    def _handle_call_keywords(self, node: ast.Call) -> None:
        for keyword in node.keywords:
            if keyword.arg is None:
                continue
            group = group_of(keyword.arg)
            if group not in COMPARABLE_GROUPS:
                continue
            found, literal = _literal_to_text(keyword.value)
            self._add(
                group,
                literal if found else None,
                origin="call_argument",
                line=node.lineno,
                confidence=0.9 if found and literal is not None else 0.7,
            )

    def _handle_seed_call(self, node: ast.Call) -> None:
        if _callable_tail(node.func) not in {"seed", "manual_seed"}:
            return
        if not node.args:
            return
        found, literal = _literal_to_text(node.args[0])
        if found:
            self._add(
                "seed",
                literal,
                origin="call_argument",
                line=node.lineno,
                confidence=0.9,
            )

    def _add(
        self,
        name: str,
        value: str | None,
        *,
        origin: str,
        line: int,
        confidence: float,
    ) -> None:
        quote = self.lines[line - 1].strip() if 0 < line <= len(self.lines) else None
        self.parameters.append(
            RepositoryParameter(
                name=name,
                value=value,
                origin=origin,
                source=Evidence(
                    kind=EvidenceKind.REPO_FILE,
                    locator=line_locator(self.root, self.path, line),
                    quote=quote or None,
                    confidence=confidence,
                ),
                confidence=confidence,
            )
        )


def _callable_tail(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _optimizer_name(node: ast.Call) -> str | None:
    tail = _callable_tail(node.func)
    if tail is not None and tail.lower() in OPTIMIZER_NAMES:
        return tail
    return None


def _literal_to_text(node: ast.AST) -> tuple[bool, str | None]:
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError):
        return False, None

    if value is None:
        return True, None
    if isinstance(value, bool):
        return True, "true" if value else "false"
    if isinstance(value, (int, float)):
        return True, str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return True, stripped or None
    return True, None
