"""Select documented Python entry points without evaluating shell text."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable
from pathlib import Path

from app.models import RepositoryEntryPoint
from app.reproduction.models import ReproductionPlan

_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
_TASKS = {
    "eval": r"(?<![a-z])(?:eval(?:uation|uate)?|test)(?![a-z])|评估|评测|测试",
    "train": r"(?<![a-z])(?:train(?:ing)?|finetune)(?![a-z])|训练|微调",
    "infer": r"(?<![a-z])(?:infer(?:ence)?|predict(?:ion)?)(?![a-z])|推理|预测",
}
_SECRET = re.compile(r"password|api[-_]?key|secret|access[-_]?token|^--token\b", re.I)
_OPTIONAL = re.compile(
    r"\s+<optional (?:command[- ]line )?(?:args|argue?ments?|options?)>\s*$", re.I,
)
_CD = re.compile(r"cd\s+([\w./-]+)\s*&&\s*(.+)")


def checked_directory(root: Path, relative: str) -> Path:
    """Resolve only real, repository-local directories on both host platforms."""
    if not re.fullmatch(r"[\w./-]+", relative) or relative.startswith("/"):
        raise ValueError("实验子目录必须是仓库内的相对路径")
    path = root
    for part in Path(relative).parts:
        if part == ".." or part.lower() == ".git":
            raise ValueError("禁止访问仓库外部或 Git 内部目录")
        path = path / part
        if path.is_symlink():
            raise ValueError("实验目录不允许符号链接")
    if not path.is_dir() or not path.resolve().is_relative_to(root):
        raise ValueError("实验目录不存在或超出仓库")
    return path


def _task(text: str) -> str | None:
    hits = [key for key, pattern in _TASKS.items() if re.search(pattern, text.lower())]
    return hits[0] if len(hits) == 1 else None


def _norm(value: str) -> str:
    return re.sub(r"[\W_]", "", value.casefold())


def _value_forms(value: str) -> set[str]:
    primary = re.split(r"[（(]", value, maxsplit=1)[0]
    normalized = _norm(primary)
    forms = {normalized} if normalized else set()
    for prefix in ("1d", "2d", "3d"):
        if normalized.startswith(prefix) and len(normalized) > len(prefix):
            forms.add(normalized[len(prefix):])
    forms.update(
        item[:-1]
        for item in list(forms)
        if len(item) > 3 and item.endswith("s")
    )
    return forms


def _matches_value(expected: str, actual: str) -> bool:
    return bool(_value_forms(expected) & _value_forms(actual))


def entry_index(args: list[str]) -> int:
    index = 1
    while index < len(args) and args[index] in {"-u", "-B"}:
        index += 1
    return index


def _parse(command: str) -> list[str] | None:
    if any(c in command for c in "\r\n\x00;&|<>\x60$\\{}"):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if len(args) < 2 or not _PYTHON.fullmatch(args[0]):
        return None
    if any(_SECRET.search(s) or s in {"-h", "--help", "--version", "-c", "--"}
           or s.startswith("[") or s == "..."
           or not s.isprintable() for s in args):
        return None
    i = entry_index(args)
    if i == len(args):
        return None
    if args[i] == "-m" and len(args) > i + 1:
        if not re.fullmatch(r"\w+(?:\.\w+)*", args[i + 1]):
            return None
    elif not re.fullmatch(r"(?:\./)?[\w./-]+\.py", args[i]) or args[i].startswith("-"):
        return None
    return args


def _locations(
    command: str, root: Path, entries: Iterable[RepositoryEntryPoint],
    *, allow_prepare: bool = False,
) -> Iterable[tuple[str, list[str]]]:
    # Also accept older inspection records retaining a Markdown prompt.
    text = re.sub(r"^(?:[>$%]\s+)+", "", command.strip())
    text = re.sub(r"\\\r?\n[ \t]*", " ", text)
    change = _CD.fullmatch(text)
    subdir, text = change.groups() if change else (".", text)
    args = _parse(_OPTIONAL.sub("", text))
    if not args:
        return
    try:
        directory = checked_directory(root, subdir)
    except ValueError:
        return
    index = entry_index(args)
    entry = args[index]
    if entry == "-m":
        module = Path(*args[index + 1].split("."))
        paths = [module.with_suffix(".py"), module / "__main__.py"]
    else:
        script = Path(entry)
        paths = [script]
        # A documented bare filename may refer to an inspected nested script.
        # Never search elsewhere for an explicitly qualified or missing path.
        if not change and entry == script.name and not (root / script).exists():
            paths = [Path(e.path) for e in entries if Path(e.path).name == script.name]
    for path in paths:
        if path.anchor or ".." in path.parts:
            continue
        if re.search(r"(^|[._-])(setup|install|download|demo|serve|convert)($|[._-])", path.stem, re.I):
            continue
        if not allow_prepare and re.search(r"(^|[._-])(prepare|preprocess)($|[._-])", path.stem, re.I):
            continue
        candidate = directory / path
        if (not candidate.is_file() or candidate.is_symlink()
                or not candidate.resolve().is_relative_to(root)):
            continue
        try:
            checked_directory(root, candidate.parent.relative_to(root).as_posix())
        except ValueError:
            continue
        cwd = directory
        if entry == path.name and path.parent != Path("."):
            cwd = candidate.parent
        relative = cwd.relative_to(root).as_posix()
        try:
            checked_directory(root, relative)
        except ValueError:
            continue
        yield relative, args


def _options(args: list[str]) -> dict[str, str] | None:
    result = {}
    for i, arg in enumerate(args):
        if arg.startswith("--"):
            name, sep, value = arg.partition("=")
            if not sep and i + 1 < len(args):
                value = args[i + 1]
            if value and not value.startswith("-"):
                if _norm(name) in result and result[_norm(name)] != value:
                    return None
                result[_norm(name)] = value
    return result


_CONFIG_SUFFIXES = (".yaml", ".yml", ".json", ".toml")


def _config_path(root: Path, subdir: str, value: str) -> Path | None:
    if value.startswith("/") or "\\" in value or ":" in value:
        return None
    try:
        path = (root / subdir / value).resolve()
        if path.is_relative_to(root) and path.is_file():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def rank_commands(
    plan: ReproductionPlan, commands: list[str], root: Path,
) -> list[list[str]]:
    """Compatibility view for callers interested only in argv."""
    return [args for _, args in rank_launches(plan, commands, root)]


def _names_command(configuration: str, args: list[str]) -> bool:
    """Only rank existing, validated argv. The plan never supplies new code."""
    quoted = re.findall(r"`([^`\n]+)`", configuration)
    for text in [configuration, *quoted]:
        try:
            if shlex.split(text) == args:
                return True
        except ValueError:
            continue
    return False


def rank_launches(
    plan: ReproductionPlan, commands: list[str], root: Path,
    entries: Iterable[RepositoryEntryPoint] = (),
) -> list[tuple[str, list[str]]]:
    """Keep a working directory with every candidate, including tied commands."""
    root = root.resolve()
    selected = next((c for c in plan.experiment_candidates
                     if c.candidate_id == plan.selected_experiment_id), None)
    if plan.selected_experiment_id and not selected:
        return []
    name = selected.experiment_name if selected else plan.experiment_name
    task = _task(name)
    dataset = (selected.dataset if selected else None) or plan.dataset
    model = selected.model if selected else None
    config = selected.configuration if selected else None
    scores = {}
    launches = (item for command in commands for item in _locations(command, root, entries))
    for subdir, args in launches:
        i = entry_index(args)
        entry = args[i + 1] if args[i] == "-m" else Path(args[i]).stem
        options = _options(args)
        if options is None:
            continue
        files = [
            _config_path(root, subdir, v) for k, v in options.items()
            if k in {"config", "cfg", "configfile"} and v.lower().endswith(_CONFIG_SUFFIXES)
        ]
        if None in files:
            continue
        # Many projects share one script between training and evaluation.
        modes = {_task(options.get(key, "")) for key in ("mode", "task", "stage")}
        modes.discard(None)
        if "istraining" in options:
            flag = options["istraining"].lower()
            if flag in {"1", "true", "0", "false"}:
                modes.add("train" if flag in {"1", "true"} else "eval")
        if any(arg in {"--eval", "--eval-only", "--eval_only", "--test-only"} for arg in args):
            modes.add("eval")
        if len(modes) > 1:
            continue
        kind = next(iter(modes), None) or _task(entry)
        if kind and task and kind != task:
            continue
        score = 10 + (30 if kind and task == kind else 0)
        for expected, keys, points in (
            (dataset, ("dataset", "datasetname", "data"), 25),
            (model, ("model", "modelname", "arch", "architecture"), 20),
        ):
            if not expected:
                continue
            explicit = [options[k] for k in keys if k in options]
            if explicit and not any(
                _matches_value(expected, value) for value in explicit
            ):
                break
            if explicit or any(
                _matches_value(expected, Path(a).stem)
                for a in args[1:]
            ):
                score += points
        else:
            if config:
                if config.lower().endswith(_CONFIG_SUFFIXES) and re.fullmatch(r"[\w./-]+", config):
                    expected_paths = {_config_path(root, d, config) for d in (".", subdir)}
                    if not expected_paths.intersection(files):
                        continue
                pairs = re.findall(r"([\w-]+)\s*[=:]\s*([\w./-]+)", config)
                if any(_norm(k) in options and options[_norm(k)] != v for k, v in pairs):
                    continue
                if any(_norm(k) in options for k, _ in pairs) or any(
                    _norm(config) == _norm(a) for a in args[1:]
                ):
                    score += 15
                if _names_command(config, args):
                    score += 20
            # Some documented experiments use a model name or a dedicated
            # dataset script instead of train.py. Require matching evidence.
            conventional = re.search(r"(^|[._-])(main|run|execute)($|[._-])", entry, re.I)
            matches_dataset = dataset and any(
                _matches_value(dataset, options.get(key, ""))
                for key in ("dataset", "datasetname", "data")
                if options.get(key)
            )
            model_name = re.split(r"[（(]", model or "", maxsplit=1)[0]
            matches_model = bool(
                model_name and _matches_value(model_name, entry)
            )
            if not (kind or conventional or matches_dataset or matches_model):
                continue
            scores[subdir, tuple(args)] = score
    best = max(scores.values(), default=0)
    return [(d, list(command)) for (d, command), score in scores.items() if score == best]


def limit_epochs(args: list[str]) -> tuple[list[str] | None, str]:
    """An explicit one-epoch request must never silently run the full job."""
    flags = {"--epochs", "--num-epochs", "--num_epochs", "--train_epochs",
             "--train-epochs", "--max-epochs", "--max_epochs",
             "--num-train-epochs", "--num_train_epochs"}
    indices = [i for i, arg in enumerate(args) if arg.partition("=")[0] in flags]
    if len(indices) == 1 and "--" not in args:
        i = indices[0]
        _, sep, value = args[i].partition("=")
        if not sep and i + 1 < len(args):
            value = args[i + 1]
        if re.fullmatch(r"[1-9][0-9]*", value):
            updated = replace_option(args, flags, "1") or args
            return updated, f"最小实验轮数 {value} → 1，仅验证执行流程"
    return None, "无法确认原有训练轮数，已跳过最小实验"


def replace_option(args: list[str], names: set[str], value: str) -> list[str] | None:
    """Change only a unique option which already has a value."""
    matches = [i for i, a in enumerate(args) if a.partition("=")[0] in names]
    if len(matches) != 1:
        return None
    i = matches[0]
    result = args.copy()
    if "=" in args[i]:
        result[i] = args[i].partition("=")[0] + "=" + value
    elif i + 1 < len(args) and not args[i + 1].startswith("-"):
        result[i + 1] = value
    else:
        return None
    return result if result != args else None
