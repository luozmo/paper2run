"""Compare paper experiment conditions with repository declarations.

Static evidence comes from dependency manifests, documented run commands,
entry-point commands and bounded AST extraction of Python parameters.
"""

from __future__ import annotations

import math
import re

from app.models import (
    ComparisonStatus,
    DependencyInfo,
    Evidence,
    EvidenceKind,
    ExperimentCategory,
    ExperimentComparison,
    ExperimentComparisonItem,
    MissingItem,
    PaperReport,
    RepoInspectionResult,
)
from app.repo_inspection.parameter_names import (
    GROUP_ALIASES,
    NUMERIC_GROUPS,
    SHORT_FLAGS,
    canonical_name,
    canonical_parameter_name,
    group_candidates,
    group_of,
)

FRAMEWORK_ALIASES: dict[str, frozenset[str]] = {
    "pytorch": frozenset({"torch", "pytorch"}),
    "torch": frozenset({"torch", "pytorch"}),
    "tensorflow": frozenset({"tensorflow", "tensorflow-gpu"}),
    "tf": frozenset({"tensorflow", "tensorflow-gpu"}),
    "jax": frozenset({"jax", "flax"}),
    "keras": frozenset({"keras"}),
    "paddle": frozenset({"paddlepaddle", "paddle"}),
    "mxnet": frozenset({"mxnet"}),
    "mindspore": frozenset({"mindspore"}),
}

GENERIC_HARDWARE = frozenset({"cuda", "gpu", "cpu", "cuda:0", "gpus"})

VERSION_PATTERN = re.compile(r"\d+(?:\.\d+)+")
FLAG_TOKEN_PATTERN = re.compile(r"^--?[A-Za-z]")
NUMBER_TOKEN = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
NUMBER_PATTERN = re.compile(rf"(?<![0-9A-Za-z_.]){NUMBER_TOKEN}")
SCIENTIFIC_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)\s*[×xX*]\s*10\s*\^?\s*([+\-]?\s*\d+)"
)

CATEGORY_GROUPS: dict[str, tuple[str, ...]] = {
    ExperimentCategory.DATASET.value: ("dataset",),
    ExperimentCategory.MODEL.value: ("model",),
    ExperimentCategory.FRAMEWORK.value: ("framework",),
    ExperimentCategory.HARDWARE.value: ("hardware",),
}

GROUP_NUMERIC_HINTS: dict[str, tuple[str, str | None]] = {
    "batch_size": (
        r"batch\s*size|batch_size|批量(?:大小)?|批大小|训练采样设置",
        None,
    ),
    "learning_rate": (
        r"learning\s*rate|learning_rate|lr|学习率",
        None,
    ),
    "epochs": (r"epochs?|训练轮数|训练轮次|轮数", r"epochs?|轮|轮次"),
    "seed": (r"random\s*seed|seed|随机种子|随机数种子|种子", None),
    "context_size": (
        r"context\s*size|context_size|上下文大小|上下文",
        None,
    ),
    "target_size": (
        r"target\s*size|target_size|目标大小|目标集大小",
        None,
    ),
    "latent_dim": (
        r"latent\s*(?:dim|dimension|size)|潜变量维度",
        None,
    ),
    "hidden_dim": (
        r"hidden\s*(?:dim|size|units|width)|隐藏层宽度|隐藏维度",
        None,
    ),
    "num_layers": (
        r"num(?:ber)?\s*(?:of\s*)?layers?|n_layers|层数",
        None,
    ),
    "weight_decay": (r"weight\s*decay|weight_decay|权重衰减", None),
    "dropout": (r"dropout|丢弃率", None),
}

CandidatePool = dict[str, list[tuple[str | None, list[Evidence]]]]


def canonical_dependency(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _normalise_value(value: str) -> str:
    text = value.strip().strip("`'\"").strip().rstrip(",.;")
    return re.sub(r"\s+", " ", text).lower()


def _normalise_math_text(value: str) -> str:
    text = value.replace("−", "-").replace("–", "-").replace("－", "-")
    return SCIENTIFIC_PATTERN.sub(
        lambda match: (
            f"{match.group(1)}e{match.group(2).replace(' ', '')}"
        ),
        text,
    )


def _numbers(value: str) -> list[float]:
    text = _normalise_math_text(value)
    numbers: list[float] = []
    for match in NUMBER_PATTERN.finditer(text):
        try:
            numbers.append(float(match.group(0)))
        except ValueError:
            continue
    return numbers


def _as_float(value: str) -> float | None:
    try:
        return float(_normalise_math_text(value).strip())
    except ValueError:
        return None


def values_match(paper_value: str, repo_value: str) -> bool:
    """Compare two values permitting ``256``/``256.0`` and ``1e-3``/``0.001``."""

    left = _normalise_value(paper_value)
    right = _normalise_value(repo_value)

    if left == right:
        return True

    left_float = _as_float(left)
    right_float = _as_float(right)
    if left_float is not None and right_float is not None:
        return math.isclose(left_float, right_float, rel_tol=1e-9)

    return False


def _paper_numbers_for_group(paper_value: str, group: str) -> list[float]:
    text = _normalise_math_text(paper_value)
    hint = GROUP_NUMERIC_HINTS.get(group)
    if hint is not None:
        keyword_pattern, unit_pattern = hint
        patterns = [
            rf"(?:{keyword_pattern})\s*[=:：]?\s*({NUMBER_TOKEN})",
        ]
        if unit_pattern:
            patterns.append(
                rf"({NUMBER_TOKEN})\s*(?:个)?\s*(?:{unit_pattern})"
            )
        for pattern in patterns:
            found = []
            for match in re.finditer(pattern, text, re.IGNORECASE):
                try:
                    found.append(float(match.group(1)))
                except ValueError:
                    continue
            if found:
                return found
    return _numbers(text)


def values_match_for_group(
    paper_value: str,
    repo_value: str,
    group: str,
) -> bool:
    """Compare a paper description with a static repository value."""

    if values_match(paper_value, repo_value):
        return True

    paper_text = _normalise_math_text(paper_value).lower()
    repo_text = _normalise_math_text(repo_value).lower()

    if group in NUMERIC_GROUPS:
        repo_numbers = _numbers(repo_text)
        if not repo_numbers:
            return False
        paper_numbers = _paper_numbers_for_group(paper_text, group)
        return any(
            math.isclose(left, right, rel_tol=1e-9)
            for left in repo_numbers
            for right in paper_numbers
        )

    if group == "optimizer":
        tail = re.split(r"[.]+", repo_text.strip())[-1]
        return bool(tail) and tail in paper_text

    if group in {"dataset", "model"}:
        repo_tokens = _tokens(repo_text)
        paper_tokens = set(_tokens(paper_text))
        return any(
            token in paper_tokens
            or (len(token) >= 3 and token in paper_text)
            for token in repo_tokens
        )

    compact_repo = _normalise_value(repo_text)
    compact_paper = _normalise_value(paper_text)
    if not compact_repo:
        return False
    if compact_repo == compact_paper:
        return True
    return len(compact_repo) >= 3 and compact_repo in compact_paper


def _tokens(value: str) -> list[str]:
    return [
        token
        for token in re.findall(r"[a-z0-9]+", value.lower())
        if token
    ]


def _merge_candidate(
    pool: CandidatePool,
    group: str,
    value: str | None,
    evidence: list[Evidence],
) -> None:
    cleaned = value.strip().strip("'\"") if value is not None else None
    if cleaned == "":
        cleaned = None
    candidates = pool.setdefault(group, [])
    for old_value, old_evidence in candidates:
        if old_value == cleaned:
            known_locations = {item.locator for item in old_evidence}
            old_evidence.extend(
                item
                for item in evidence
                if item.locator not in known_locations
            )
            return
    candidates.append((cleaned, list(evidence)))


def _add_command_candidates(
    pool: CandidatePool,
    command: str,
    evidence: list[Evidence],
) -> None:
    tokens = command.split()
    for index, token in enumerate(tokens):
        name: str | None = None
        value: str | None = None

        if (
            token in {"-m", "-c"}
            and index > 0
            and tokens[index - 1].lower().startswith("python")
        ):
            continue

        if token.startswith("--") and len(token) > 2:
            body = token[2:]
            if "=" in body:
                body, value = body.split("=", 1)
            name = body
        elif (
            token.startswith("-")
            and not token.startswith("--")
            and len(token) == 2
        ):
            name = SHORT_FLAGS.get(token[1])

        if name is None:
            continue

        if value is None and index + 1 < len(tokens):
            following = tokens[index + 1]
            if not FLAG_TOKEN_PATTERN.match(following):
                value = following
        if value is None:
            continue

        group = canonical_parameter_name(name)
        _merge_candidate(pool, group, value, evidence)


def _collect_candidates(
    repository: RepoInspectionResult,
) -> CandidatePool:
    pool: CandidatePool = {}

    for index, command in enumerate(repository.run_commands):
        evidence = [
            Evidence(
                kind=EvidenceKind.REPO_FILE,
                locator=f"run_commands[{index}]",
                quote=command,
                confidence=0.85,
            )
        ]
        _add_command_candidates(pool, command, evidence)

    for entry_point in repository.entry_points:
        if not entry_point.command:
            continue
        evidence = list(entry_point.evidence)
        if not evidence:
            evidence = [
                Evidence(
                    kind=EvidenceKind.REPO_FILE,
                    locator=entry_point.path,
                    quote=entry_point.command,
                    confidence=entry_point.confidence,
                )
            ]
        _add_command_candidates(pool, entry_point.command, evidence)

    for parameter in repository.parameters:
        group = group_of(parameter.name)
        _merge_candidate(
            pool,
            group,
            parameter.value,
            [parameter.source],
        )

    return pool


def _parameter_groups(
    parameter_name: str,
    category: ExperimentCategory,
) -> tuple[str, ...]:
    groups = list(group_candidates(parameter_name))
    if not any(group in GROUP_ALIASES for group in groups):
        for group in CATEGORY_GROUPS.get(category.value, ()):
            if group not in groups:
                groups.append(group)
    return tuple(groups)


def _select_candidate(
    pool: CandidatePool,
    groups: tuple[str, ...],
    paper_value: str,
) -> tuple[str, str, str | None, list[Evidence]] | None:
    mismatch: tuple[str, str, str | None, list[Evidence]] | None = None
    unparsed: tuple[str, str, str | None, list[Evidence]] | None = None

    for group in groups:
        candidates = pool.get(group, [])
        if not candidates:
            continue

        for value, evidence in candidates:
            if value is not None and values_match_for_group(
                paper_value,
                value,
                group,
            ):
                return ("match", group, value, evidence)

        with_values = [
            (value, evidence)
            for value, evidence in candidates
            if value is not None
        ]
        distinct_values = {value for value, _ in with_values}
        if len(distinct_values) > 1 and unparsed is None:
            merged_evidence: list[Evidence] = []
            seen_locations: set[str] = set()
            for _, evidence_items in candidates:
                for item in evidence_items:
                    if item.locator in seen_locations:
                        continue
                    seen_locations.add(item.locator)
                    merged_evidence.append(item)
                    if len(merged_evidence) >= 10:
                        break
            unparsed = (
                "present_but_unparsed",
                group,
                None,
                merged_evidence,
            )
        elif with_values and mismatch is None:
            value, evidence = with_values[0]
            mismatch = ("mismatch", group, value, evidence)
        elif not with_values and unparsed is None:
            unparsed = (
                "present_but_unparsed",
                group,
                None,
                candidates[0][1],
            )

    return mismatch or unparsed


def _dependency_for_framework(
    paper_value: str, dependencies: list[DependencyInfo]
) -> DependencyInfo | None:
    tokens = [
        token
        for token in re.split(r"[^a-z0-9.]+", paper_value.lower())
        if token
    ]
    candidates: set[str] = set()
    for token in tokens:
        candidates.update(FRAMEWORK_ALIASES.get(token, frozenset()))

    if not candidates:
        candidates = {canonical_dependency(paper_value)} | set(tokens)

    for dependency in dependencies:
        if canonical_dependency(dependency.name) in candidates:
            return dependency

    for dependency in dependencies:
        if canonical_dependency(dependency.name) in tokens:
            return dependency

    return None


def _versions_compatible(paper_value: str, dependency: DependencyInfo) -> bool:
    paper_versions = VERSION_PATTERN.findall(paper_value)
    repo_versions = VERSION_PATTERN.findall(dependency.version or "")

    if not paper_versions or not repo_versions:
        return True

    return any(
        repo.startswith(paper) or paper.startswith(repo)
        for paper in paper_versions
        for repo in repo_versions
    )


class ExperimentComparer:
    """Build an ``ExperimentComparison`` from a paper and an inspection."""

    def compare(
        self,
        *,
        paper: PaperReport,
        repository: RepoInspectionResult,
    ) -> ExperimentComparison:
        parameters = paper.experiment_parameters
        candidates = _collect_candidates(repository)
        dependencies = repository.dependencies

        items: list[ExperimentComparisonItem] = []
        missing: list[MissingItem] = []
        unparsed: list[MissingItem] = []
        warnings: list[str] = []

        if not parameters:
            warnings.append("论文中未抽取到实验参数，无法生成条件对比。")

        if (
            not dependencies
            and not repository.entry_points
            and not repository.run_commands
            and not repository.parameters
        ):
            warnings.append(
                "仓库中既未解析到依赖清单也未找到运行命令或源码参数，"
                "对比结论可能偏向 missing_in_repository。"
            )

        for parameter in parameters:
            category = ExperimentCategory(parameter.category)
            evidence = list(parameter.evidence)
            note: str | None = None
            repo_value: str | None = None
            status = ComparisonStatus.UNKNOWN

            groups = _parameter_groups(parameter.name, category)
            resolved = _select_candidate(
                candidates,
                groups,
                parameter.value,
            )

            if resolved is not None:
                outcome, group, value, candidate_evidence = resolved
                evidence.extend(candidate_evidence)
                if outcome == "match":
                    status = ComparisonStatus.MATCH
                    repo_value = value
                elif outcome == "mismatch":
                    status = ComparisonStatus.MISMATCH
                    repo_value = value
                    note = (
                        f"仓库中存在参数 {group} 的静态值，"
                        "但未能与论文描述直接对齐"
                    )
                else:
                    status = ComparisonStatus.PRESENT_BUT_UNPARSED
                    note = (
                        f"仓库中存在参数 {group} 的声明线索，"
                        "但静态解析未能确定具体取值"
                    )

                if (
                    category is ExperimentCategory.HARDWARE
                    and status is ComparisonStatus.MISMATCH
                    and repo_value is not None
                ):
                    normalised_repo = _normalise_value(repo_value)
                    if normalised_repo in GENERIC_HARDWARE:
                        status = ComparisonStatus.UNKNOWN
                        note = "仓库只声明了设备类型，无法确认具体硬件型号"
                    elif re.fullmatch(r"\d+", normalised_repo):
                        status = ComparisonStatus.UNKNOWN
                        note = (
                            "仓库只声明了 GPU 编号或数量，"
                            "无法确认具体硬件型号"
                        )

            elif category is ExperimentCategory.FRAMEWORK:
                dependency = _dependency_for_framework(
                    parameter.value,
                    dependencies,
                )
                if dependency is not None:
                    repo_value = f"{dependency.name}{dependency.version or ''}"
                    evidence.append(dependency.source)
                    compatible = _versions_compatible(
                        parameter.value,
                        dependency,
                    )
                    status = (
                        ComparisonStatus.MATCH
                        if compatible
                        else ComparisonStatus.MISMATCH
                    )
                    if not dependency.version:
                        note = "依赖清单未声明版本"

            elif category in (
                ExperimentCategory.MODEL,
                ExperimentCategory.DATASET,
            ):
                dependency = _dependency_for_framework(
                    parameter.value,
                    dependencies,
                )
                if dependency is not None:
                    repo_value = f"{dependency.name}{dependency.version or ''}"
                    evidence.append(dependency.source)
                    status = ComparisonStatus.MATCH
                    note = "仅在依赖清单中匹配到同名依赖，未核对实际配置"

            if status is ComparisonStatus.PRESENT_BUT_UNPARSED:
                unparsed.append(
                    MissingItem(
                        field=f"experiment_parameters.{parameter.name}",
                        description=(
                            f"论文中的实验参数 {parameter.name}="
                            f"{parameter.value} 在仓库中存在声明线索，"
                            "但静态解析未能识别具体取值"
                        ),
                        reason=(
                            "仓库代码中存在相关参数，"
                            "但当前静态解析无法确定可比较的字面值"
                        ),
                    )
                )
            elif repo_value is None:
                status = ComparisonStatus.MISSING_IN_REPOSITORY
                missing.append(
                    MissingItem(
                        field=f"experiment_parameters.{parameter.name}",
                        description=(
                            f"论文中的实验参数 {parameter.name}="
                            f"{parameter.value} 未在仓库中找到对应声明"
                        ),
                        reason=(
                            "仓库依赖清单、运行命令和源码静态解析中"
                            "均未出现该参数的取值"
                        ),
                    )
                )

            items.append(
                ExperimentComparisonItem(
                    name=parameter.name,
                    category=category,
                    paper_value=parameter.value,
                    repo_value=repo_value,
                    status=status,
                    evidence=evidence,
                    notes=note,
                )
            )

        if unparsed:
            warnings.append(
                f"有 {len(unparsed)} 项论文实验参数在仓库中存在声明线索，"
                "但静态未解析出具体取值，需要人工确认。"
            )
        if missing:
            warnings.append(
                f"有 {len(missing)} 项论文实验参数在仓库中缺失"
                "（未找到对应声明），复现前需要人工确认。"
            )

        return ExperimentComparison(
            items=items,
            missing_items=missing,
            unparsed_items=unparsed,
            warnings=warnings,
        )


def build_evidence_from_command(
    *, locator: str, quote: str
) -> Evidence:
    """Convenience helper for callers that cite a documented command."""

    return Evidence(
        kind=EvidenceKind.REPO_FILE,
        locator=locator,
        quote=quote,
    )