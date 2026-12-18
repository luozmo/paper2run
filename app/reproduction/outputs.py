"""Route known file outputs into the per-run writable mount."""

from __future__ import annotations

import ast
import re
from pathlib import Path, PurePosixPath

from app.models import RepoInspectionResult
from app.reproduction.commands import entry_index, replace_option


_FILES = {
    "--output": {"--output", "--output-file", "--output_file", "--output-path", "--output_path", "-o"},
    "--log": {"--log", "--log-file", "--log_file", "--log-path", "--log_path", "-l"},
}
_SUFFIXES = {
    ".csv", ".tsv", ".json", ".jsonl", ".txt", ".log", ".npy", ".npz",
    ".pt", ".pth", ".pkl", ".parquet", ".emb", ".emd", ".vec", ".bin",
}
_DECLARATION = re.compile(
    r"""add_argument\(\s*(?:['"]-\w['"]\s*,\s*)?['"](--[\w-]+)['"]"""
)


def _filename(value: str) -> str | None:
    """Leave flags, streams, URLs and ambiguous directory values untouched."""
    if not value or value.startswith(("-", "/dev/")) or "://" in value:
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    if PurePosixPath(name).suffix.lower() not in _SUFFIXES:
        return None
    name = re.sub(r"[^\w.-]", "_", name)[-80:]
    if re.fullmatch(r"(?:con|nul|prn|aux|com[1-9]|lpt[1-9])\..*", name, re.I):
        name = "_" + name
    return name


def _parser_sources(root: Path, directory: str, args: list[str]) -> set[str]:
    """Limit inference to the selected script and directly imported sibling modules."""
    entry = args[entry_index(args)]
    if not entry.endswith(".py"):
        return set()
    try:
        script = (root / directory / entry).resolve()
        if not script.is_relative_to(root) or script.stat().st_size > 512 * 1024:
            return set()
        tree = ast.parse(script.read_bytes())
    except (OSError, ValueError, SyntaxError, RecursionError):
        return set()
    sources = {script.relative_to(root).as_posix()}
    for node in tree.body:
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level <= 1:
            modules = [node.module]
        else:
            continue
        for module in modules:
            if "." not in module:
                sources.add(script.with_name(module + ".py").relative_to(root).as_posix())
    return sources


def with_output_defaults(
    args: list[str], directory: str, root: Path, inspection: RepoInspectionResult,
) -> list[str]:
    """Only add a flag when inspection found a unique literal argparse file default."""
    names = {arg.partition("=")[0] for arg in args}
    if names & {"--config", "--cfg", "--config-file", "--config_file", "-c"}:
        return args
    defaults = [
        (match[1], p) for p in inspection.parameters
        if p.origin == "argparse" and (match := _DECLARATION.search(p.source.quote or ""))
    ]
    if not defaults:
        return args
    sources = _parser_sources(root.resolve(), directory, args)
    result = list(args)
    for flag, aliases in _FILES.items():
        if names & (aliases | {flag + "-dir", flag + "_dir"}):
            continue
        matches = [
            (option, p) for option, p in defaults if option in aliases
            and p.source.locator.rpartition(":")[0] in sources
        ]
        if len(matches) != 1:
            continue
        option, param = matches[0]
        if param.value and _filename(param.value):
            result.extend([option, param.value])
    return result


def route_outputs(args: list[str]) -> list[str]:
    """Keep argv boundaries intact and avoid merging two different output files."""
    result = replace_option(args, {"--output-dir", "--output_dir"}, "/outputs") or list(args)
    used = set()
    for flag, aliases in _FILES.items():
        indices = [i for i, a in enumerate(args) if a.partition("=")[0] in aliases]
        if len(indices) != 1:
            continue
        i = indices[0]
        option, sep, value = args[i].partition("=")
        if option.startswith("--") and (sep or i + 1 < len(args)):
            name = _filename(value if sep else args[i + 1])
            if name:
                if name.casefold() in used:
                    name = flag[2:] + "-" + name
                used.add(name.casefold())
                result = replace_option(result, {option}, "/outputs/" + name) or result
    return result
