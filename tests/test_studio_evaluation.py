"""No GitHub, DSH, Docker or paper downloads in this suite."""

from zipfile import ZipFile

import pytest

from app.models import RepoCandidate
from app.studio.evaluation.benchmark import aggregate, combine, discovery_score
from app.studio.evaluation.cases import CASES, STAGES
from app.studio.evaluation.materials import snapshot
from app.studio.evaluation.review import assess, review
from app.studio.jobs import save_json

NDP = CASES[0]


def test_second_place_is_not_a_top_hit():
    rank, score = discovery_score(
        NDP, [RepoCandidate(url=CASES[1].repo_url), RepoCandidate(url=NDP.repo_url)]
    )
    assert rank == 2 and score["status"] == "incorrect"
    assert discovery_score(NDP, [])[1]["status"] == "incorrect"


def test_wrong_archive_prefix(tmp_path):
    path = NDP.archive(tmp_path)
    path.parent.mkdir()
    with ZipFile(path, "w") as z:
        z.writestr("not-ndp/README.md", "irrelevant")
    with pytest.raises(ValueError), snapshot(NDP, tmp_path):
        pass


def reference(tmp_path):
    folder = tmp_path / "ndp" / "1"
    folder.mkdir(parents=True)
    save_json(
        folder / "reference.json",
        {
            "case": "ndp",
            "evidence": "reviewed test run",
            "dataset": "Sines",
            "mode": "repository",
            "experiment": "test",
            "tolerance": 0.05,
            "run": "success",
            "execution_verified": True,
            "value": 0.021,
            "line": "test MSE=0.021",
        },
    )
    return folder


def test_uncovered_stage_not_in_denominator(tmp_path):
    reference(tmp_path)
    summary = review(tmp_path)
    assert all(
        count["planned"] == 1 and count["judged"] == count["repeated"] == 0
        for count in summary["stages"]
    )


def test_no_mixed_status_stability(tmp_path):
    folder = reference(tmp_path)
    absent = assess(folder, NDP)
    save_json(
        folder / "result.json",
        {"paper": {"title": NDP.title}, "repo_candidates": [{"url": NDP.repo_url}]},
    )
    run = assess(folder, NDP)
    assert combine([absent, run])["discovery"]["status"] == "uncertain"
    assert combine([run, run])["discovery"]["stable"]
    assert aggregate([{"stages": combine([run])}])[0]["repeated"] == 0
    save_json(folder / "result.json", {"paper": {"title": NDP.title}})
    failed = assess(folder, NDP)
    assert combine([failed, run])["discovery"]["status"] == "incorrect"
    assert combine([failed, run])["discovery"]["stable"] is False


@pytest.fixture
def complete(tmp_path):
    folder = reference(tmp_path)
    save_json(
        folder / "result.json",
        {"paper": {"title": NDP.title}, "repo_candidates": [{"url": NDP.repo_url}]},
    )
    target = {
        "name": "MSE",
        "paper_value": 0.0209,
        "paper_value_text": "2.09 × 10⁻²",
        "evidence": [{"locator": "Table 1"}],
    }
    (folder / "planning").mkdir()
    save_json(
        folder / "planning/reproduction_plan.json",
        {
            "paper_title": NDP.title,
            "repository_url": NDP.repo_url,
            "repository_status": "official",
            "experiment_name": "test",
            "dataset": "Sines",
            "dataset_plan": {"mode": "repository"},
            "selection_reason": "test",
            "metric": target,
            "tolerance_relative": 0.05,
            "tolerance_reason": "test",
            "success_definition": "test",
            "steps": [{"id": "1", "goal": "test"}],
        },
    )
    (folder / "reproduction").mkdir()
    observed = {
        "name": "MSE",
        "value": 0.021,
        "raw_text": "test MSE=0.021",
        "source": {"kind": "run_log", "locator": "test.log"},
    }
    output = {
        "experiment_name": "test",
        "status": "reproduced",
        "warnings": [],
        "device_probe": None,
        "experiment_run": {
            "status": "success",
            "exit_code": 0,
            "command": ["python", "test.py"],
        },
        "observations": [observed],
        "verdict": {
            "status": "reproduced",
            "summary": "test",
            "comparisons": [
                {
                    "target": target,
                    "observation": observed.copy(),
                    "status": "match",
                    "reason": "test",
                    "within_tolerance": True,
                }
            ],
        },
    }
    return folder, output


def grade(complete):
    folder, output = complete
    save_json(folder / "reproduction/result.json", output)
    return assess(folder, NDP)["stages"]


def test_external_complete(complete):
    stages = grade(complete)
    assert all(stages[k]["status"] == "correct" for k in STAGES)


def test_training_line_without_status_change(complete):
    complete[1]["observations"][0]["raw_text"] = "train MSE=0.021"
    stages = grade(complete)
    assert stages["metrics"]["status"] == "incorrect"
    assert stages["evaluation"]["status"] != "correct"


def test_wrong_overall_status_only(complete):
    complete[1]["status"] = "not_reproduced"
    stages = grade(complete)
    assert stages["metrics"]["status"] == "correct"
    assert stages["evaluation"]["status"] == "incorrect"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("name", "BLEU"),
        ("raw_text", "train MSE=0.021"),
        ("unit", "%"),
        ("value", 0.0215),
    ],
)
def test_comparison_observation_independent_of_extraction(complete, key, value):
    complete[1]["verdict"]["comparisons"][0]["observation"][key] = value
    stages = grade(complete)
    assert stages["metrics"]["status"] == "correct"
    assert stages["evaluation"]["status"] == "incorrect"


@pytest.mark.parametrize(
    "change",
    [
        {"experiment_name": "unrelated"},
        {"experiment_run": None},
        {"experiment_run": {"status": "failed", "exit_code": 1}},
        {"experiment_run": {"status": "timeout"}},
        {"experiment_run": {"status": "success", "exit_code": 1}},
        {"experiment_run": {"status": "success"}},
        {"stages": [{"stage": "experiment", "status": "failed", "message": "failed"}]},
    ],
)
def test_failing_or_unrelated_experiment_blocks_later_marks(complete, change):
    complete[1].update(change)
    stages = grade(complete)
    assert stages["experiment"]["status"] == "incorrect"
    for stage in ("metrics", "evaluation"):
        assert stages[stage]["status"] == "uncovered"


@pytest.mark.parametrize("phase", ["metrics", "experiment"])
def test_unconfigured_stage_blocks_downstream(complete, phase):
    complete[1]["stages"] = [
        {"stage": phase, "status": "not_configured", "message": "pending"}
    ]
    stages = grade(complete)
    assert stages["metrics"]["status"] == "uncovered"
    assert stages["evaluation"]["status"] == "uncovered"


@pytest.mark.parametrize(
    "options", [[], [{"url": CASES[1].repo_url}, {"url": NDP.repo_url}]]
)
def test_original_automatic_ranking_overrides_manual_selection(complete, options):
    folder, _ = complete
    save_json(folder / "discovery.json", options)
    first = assess(folder, NDP)
    assert first["stages"]["discovery"]["status"] == "incorrect"
    assert first["rank"] == (2 if options else None)
