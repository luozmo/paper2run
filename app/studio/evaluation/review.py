"""Evaluate existing team outputs against an independent per-run reference."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.models import PaperReport, RepoCandidate
from app.reproduction import ReproductionPlan
from app.studio.jobs import save_json
from app.studio.papers import compatible_result

from .benchmark import combine, discovery_score, make_summary, metadata, outcome
from .cases import CASES, STAGES


class Reference(BaseModel):
    """Prepared by the reviewer, not inferred from the output being scored."""

    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, str_strip_whitespace=True
    )
    case: str
    evidence: str = Field(min_length=1)
    dataset: str = Field(min_length=1)
    mode: Literal["repository", "local", "download"]
    experiment: str = Field(min_length=1)
    tolerance: float = Field(gt=0, le=0.25)
    run: Literal["success", "failed", "timeout", "cancelled"] | None = None
    # True only after the assessor checked actual command, data, and output.
    execution_verified: bool | None = None
    unit: str | None = None
    value: float | None = None
    line: str | None = Field(default=None, min_length=1)


def marked(ok, reason, value):
    return outcome("correct" if ok else "incorrect", reason, value)


def automatic_ranking(directory):
    original = directory / "discovery.json"
    if original.is_file():
        raw = json.loads(original.read_bytes())
        if isinstance(raw, dict):
            raw = raw.get("candidates", raw.get("repo_candidates"))
        return TypeAdapter(list[RepoCandidate]).validate_python(raw)
    report_path = directory / "result.json"
    if report_path.is_file():
        return PaperReport.model_validate_json(report_path.read_bytes()).repo_candidates
    return None


def matches_observation(item, case, ref):
    return bool(
        item
        and item.name.casefold() == case.metric.casefold()
        and item.unit == ref.unit
        and math.isclose(item.value, ref.value)
        and item.source.kind == "run_log"
        and item.raw_text.strip() == ref.line
    )


def assess(directory: Path, case):
    """Read only fixed workspace filenames. Never follow paths inside a result."""
    ref = Reference.model_validate_json((directory / "reference.json").read_bytes())
    if ref.case != case.id:
        raise ValueError("参考案例与当前目录不一致")
    plan_path = directory / "planning" / "reproduction_plan.json"
    result_path = directory / "reproduction" / "result.json"
    stages = {
        stage: outcome("uncovered", "缺少对应文件或独立依据。") for stage in STAGES
    }
    rank = None
    top = None
    candidates = automatic_ranking(directory)
    if candidates is not None:
        rank, stages["discovery"] = discovery_score(case, candidates)
        top = candidates[0].url if candidates else None
    if plan_path.is_file():
        plan = ReproductionPlan.model_validate_json(plan_path.read_bytes())
        actual_mode = plan.dataset_plan.mode if plan.dataset_plan else None
        same_data = (
            plan.dataset == ref.dataset
            and actual_mode == ref.mode
            and plan.experiment_name == ref.experiment
            and plan.repository_url.rstrip("/").removesuffix(".git").casefold()
            == case.repo_url.casefold()
        )
        stages["dataset"] = marked(
            same_data,
            "核对指定仓库、实验、数据集名称和获取方式。",
            [plan.dataset, actual_mode, plan.experiment_name, plan.repository_url],
        )
    if result_path.is_file():
        result = compatible_result(json.loads(result_path.read_bytes()))
        run = result.experiment_run
        active = {s.stage: s.status for s in result.stages}
        same_run = False
        if (
            ref.run is not None
            and ref.execution_verified is not None
            and active.get("experiment") not in {"skipped", "not_configured"}
        ):
            same_run = (
                ref.execution_verified
                and result.experiment_name == ref.experiment
                and run is not None
                and run.status == ref.run
                and (ref.run != "success" or run.exit_code == 0)
                and (ref.run != "success" or active.get("experiment") != "failed")
            )
            stages["experiment"] = marked(
                same_run,
                "核对实际执行记录、命令与产物的独立复查、退出状态。",
                [
                    result.experiment_name,
                    run.status if run else None,
                    run.exit_code if run else None,
                ],
            )
        if (
            same_run
            and ref.value is not None
            and ref.line
            and ref.execution_verified
            and ref.run == "success"
        ):
            if active.get("metrics") not in {"skipped", "not_configured"}:
                values = [
                    o
                    for o in result.observations
                    if o.name.casefold() == case.metric.casefold()
                ]
                ok = (
                    len(values) == 1
                    and active.get("metrics") != "failed"
                    and matches_observation(values[0], case, ref)
                )
                stages["metrics"] = marked(
                    ok,
                    "核对名称、数值、单位以及独立标注的完整日志行。",
                    [[o.value, o.unit, o.raw_text] for o in values],
                )
            if stages["metrics"]["status"] != "uncovered" and active.get(
                "evaluation"
            ) not in {"skipped", "not_configured"}:
                comparisons = result.verdict.comparisons if result.verdict else []
                comp = comparisons[0] if len(comparisons) == 1 else None
                expected = (
                    abs(ref.value - case.target) / abs(case.target) <= ref.tolerance
                )
                status = "reproduced" if expected else "not_reproduced"
                ok = bool(
                    comp
                    and stages["metrics"]["status"] == "correct"
                    and active.get("evaluation") != "failed"
                    and comp.target.name.casefold() == case.metric.casefold()
                    and comp.target.unit == ref.unit
                    and math.isclose(comp.target.paper_value, case.target)
                    and matches_observation(comp.observation, case, ref)
                    and comp.within_tolerance == expected
                    and comp.status == ("match" if expected else "mismatch")
                    and result.verdict.status == status
                    and result.status == status
                )
                stages["evaluation"] = marked(
                    ok,
                    f"按论文目标与独立实测值复算，期望 {status}。",
                    [
                        result.status,
                        result.verdict.status if result.verdict else None,
                        comp.target.paper_value if comp else None,
                        comp.status if comp else None,
                        comp.observation.raw_text
                        if comp and comp.observation
                        else None,
                    ],
                )
        elif ref.run == "success" and not same_run:
            for key in ("metrics", "evaluation"):
                stages[key] = outcome(
                    "uncovered", "缺少可核对的同一实验成功记录，未给后续阶段计分。"
                )
    return {
        "rank": rank,
        "top_url": top,
        "stages": stages,
        "inspection": None,
        "pages": None,
        "evidence": ref.evidence,
    }


def review(root: Path):
    cases = []
    for case in CASES:
        directories = sorted(
            path.parent for path in (root / case.id).glob("*/reference.json")
        )
        if not directories:
            continue
        rounds = [assess(d, case) for d in directories]
        row = metadata(case)
        row.update(rounds[0], rounds=rounds, stages=combine(rounds))
        cases.append(row)
    if not cases:
        raise ValueError("找不到 <案例>/<轮次>/reference.json。")
    summary = make_summary(cases, "external", max(len(c["rounds"]) for c in cases))
    save_json(root / "external-summary.json", summary)
    return summary
