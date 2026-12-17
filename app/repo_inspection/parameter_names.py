"""Canonical parameter names and aliases shared by repository inspection."""

from __future__ import annotations

import re

GROUP_ALIASES: dict[str, frozenset[str]] = {
    "batch_size": frozenset(
        {
            "batch_size",
            "batchsize",
            "bs",
            "batch",
            "train_batch_size",
        }
    ),
    "learning_rate": frozenset(
        {
            "learning_rate",
            "learningrate",
            "lr",
            "initial_lr",
            "base_lr",
            "train_learning_rate",
        }
    ),
    "epochs": frozenset(
        {
            "epochs",
            "epoch",
            "num_epochs",
            "n_epochs",
            "max_epochs",
            "num_train_epochs",
            "train_epochs",
        }
    ),
    "seed": frozenset(
        {"seed", "seeds", "random_seed", "manual_seed", "torch_seed"}
    ),
    "optimizer": frozenset(
        {"optimizer", "optim", "opt", "optimizer_type", "optimizer_name"}
    ),
    "dataset": frozenset(
        {
            "dataset",
            "datasets",
            "data",
            "dataset_name",
            "data_dir",
            "data_path",
            "train_data",
            "data_name",
        }
    ),
    "model": frozenset(
        {
            "model",
            "models",
            "model_name",
            "model_type",
            "arch",
            "architecture",
            "backbone",
            "network",
        }
    ),
    "framework": frozenset(
        {"framework", "library", "lib", "backend", "toolkit"}
    ),
    "hardware": frozenset(
        {"hardware", "device", "gpu", "gpus", "accelerator", "cuda"}
    ),
    "precision": frozenset(
        {"precision", "dtype", "amp", "mixed_precision", "fp16", "bf16"}
    ),
    "weight_decay": frozenset({"weight_decay", "wd", "l2"}),
    "dropout": frozenset({"dropout", "dropout_rate", "drop_rate"}),
    "context_size": frozenset(
        {"context_size", "context", "n_context", "num_context"}
    ),
    "target_size": frozenset(
        {"target_size", "n_target", "num_target", "extra_target_size"}
    ),
    "latent_dim": frozenset(
        {
            "latent_dim",
            "latent_size",
            "latent_dimension",
            "dim_l",
            "l_dim",
            "ldim",
        }
    ),
    "hidden_dim": frozenset(
        {"hidden_dim", "hidden_size", "hidden_units", "hidden_width"}
    ),
    "num_layers": frozenset({"num_layers", "n_layers", "layers"}),
}

NAME_TO_GROUP: dict[str, str] = {
    alias: group for group, aliases in GROUP_ALIASES.items() for alias in aliases
}

CHINESE_GROUP_KEYWORDS: dict[str, tuple[str, ...]] = {
    "epochs": ("训练轮数", "训练轮次", "轮数", "epochs", "epoch"),
    "batch_size": (
        "批量大小",
        "批大小",
        "批次大小",
        "批量",
        "训练采样设置",
        "batch size",
        "batch_size",
    ),
    "learning_rate": ("学习率", "learning rate", "learning_rate"),
    "seed": ("随机种子", "随机数种子", "种子", "seed"),
    "optimizer": ("优化器", "optimizer"),
    "dataset": (
        "数据集",
        "数据划分",
        "数据划分与规模",
        "数据",
        "dataset",
    ),
    "model": (
        "模型架构",
        "模型结构",
        "模型变体",
        "模型",
        "model",
        "architecture",
    ),
    "framework": ("框架", "依赖库", "framework", "library"),
    "hardware": ("实验硬件", "硬件", "显卡", "gpu", "cuda"),
    "precision": ("精度", "precision", "dtype"),
    "weight_decay": ("权重衰减", "weight decay", "weight_decay"),
    "dropout": ("丢弃率", "dropout"),
    "context_size": ("上下文大小", "context size", "context_size", "上下文"),
    "target_size": (
        "目标大小",
        "目标集大小",
        "target size",
        "target_size",
        "extra target size",
    ),
    "latent_dim": (
        "潜变量维度",
        "latent dimension",
        "latent ode 维度",
        "latent_dim",
    ),
    "hidden_dim": ("隐藏层宽度", "隐藏维度", "hidden size", "hidden_dim"),
    "num_layers": ("层数", "num layers", "num_layers"),
}

SHORT_FLAGS: dict[str, str] = {
    "b": "batch_size",
    "lr": "learning_rate",
    "e": "epochs",
    "s": "seed",
    "opt": "optimizer",
    "m": "model",
}

NUMERIC_GROUPS = frozenset(
    {
        "batch_size",
        "learning_rate",
        "epochs",
        "seed",
        "weight_decay",
        "dropout",
        "context_size",
        "target_size",
        "latent_dim",
        "hidden_dim",
        "num_layers",
    }
)

COMPARABLE_GROUPS = frozenset(GROUP_ALIASES)


def canonical_name(value: str) -> str:
    """Normalise identifiers: ``Batch-Size`` -> ``batch_size``."""

    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def group_candidates(name: str) -> tuple[str, ...]:
    """Return canonical groups suggested by an English or Chinese name."""

    canonical = canonical_name(name)
    candidates: list[str] = []
    if canonical in NAME_TO_GROUP:
        candidates.append(NAME_TO_GROUP[canonical])

    lowered = name.strip().lower()
    allow_phrase_matching = _contains_cjk(lowered) or " " in lowered
    if allow_phrase_matching:
        for group, keywords in CHINESE_GROUP_KEYWORDS.items():
            if any(_keyword_present(lowered, keyword) for keyword in keywords):
                candidates.append(group)

    if not candidates:
        candidates.append(canonical or "unclassified")

    return tuple(dict.fromkeys(candidates))


def _contains_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def _keyword_present(text: str, keyword: str) -> bool:
    lowered_keyword = keyword.lower()
    if _contains_cjk(lowered_keyword):
        return lowered_keyword in text
    return (
        re.search(
            rf"(?<![a-z0-9_]){re.escape(lowered_keyword)}(?![a-z0-9_])",
            text,
        )
        is not None
    )


def group_of(name: str) -> str:
    """Return the highest-priority canonical group for a parameter name."""

    return group_candidates(name)[0]


def canonical_parameter_name(flag_or_name: str) -> str:
    """Normalise an argparse flag or identifier into a canonical group."""

    raw = flag_or_name.lstrip("-").replace("-", "_").lower()
    if raw in SHORT_FLAGS:
        return SHORT_FLAGS[raw]
    return group_of(raw)