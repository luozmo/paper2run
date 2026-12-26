"""Small invented examples for the reader, experiment and launch decisions."""

import hashlib
from types import SimpleNamespace

import pytest
from docx import Document
from test_studio_team import REPO, _plan

from app.models import (
    DependencyInfo,
    ExperimentComparison,
    PaperMetadata,
    PaperReport,
    RepoCandidate,
    RepoInspectionResult,
)
from app.reproduction import ReproductionPlan
from app.studio import experiments, reading


def test_wrap_preserves_hyphen_and_corrects_split_word():
    from app.studio.papers import _join_title

    assert (
        _join_title(["A LOW-RANK FORE-", "CASTING MODEL"], "Our forecasting model")
        == "A LOW-RANK FORECASTING MODEL"
    )
    assert _join_title(["A LOW-", "RANK MODEL"], "low-rank") == "A LOW-RANK MODEL"


def test_context_distinguishes_author_link_and_related_work():
    tool = "https://github.com/example/third-framework"
    bibliography = "https://github.com/example/awesome-readings"
    pages = [
        SimpleNamespace(
            page_number=1,
            text=f"Layer = a + b. Our framework uses {tool}. See {bibliography}.",
        ),
        SimpleNamespace(
            page_number=4, text=f"X = θ + δ. Our code is available at {REPO}."
        ),
    ]
    index = reading.link_index(
        SimpleNamespace(pages=pages), [(2, "https://github.com/example/extra")]
    )
    options = [
        RepoCandidate(url=bibliography),
        RepoCandidate(url=tool),
        RepoCandidate(url=REPO),
    ]
    original = [c.url for c in options]
    shown = reading.present(options, index)
    assert [c.url for c in options] == original
    assert shown[0]["url"] == REPO
    assert shown[0]["link"]["page"] == 4
    assert "Our code" in shown[0]["link"]["quote"]
    assert "θ" not in shown[0]["link"]["quote"]
    assert shown[-1]["link"]["role"] == "资料清单"
    assert "框架" in shown[1]["link"]["role"]
    assert index["https://github.com/example/extra"]["page"] == 2
    enriched = reading.with_evidence(options, index)
    assert enriched[2].evidence[0].page == 4 and not options[2].evidence
    assert (
        "第三方"
        in reading.describe(
            RepoCandidate(url=REPO, official_status="third_party"), index
        )["role"]
    )
    assert "待核对" in reading.describe(RepoCandidate(url=REPO), {})["role"]


def test_negative_statements_are_not_proof():
    doc = SimpleNamespace(
        pages=[
            SimpleNamespace(page_number=3, text=f"Our code is not available at {REPO}")
        ]
    )
    info = reading.describe(RepoCandidate(url=REPO), reading.link_index(doc))
    assert info["rank"] > 2


def test_report_exports_use_same_counts_and_no_rank(tmp_path):
    deps = [
        DependencyInfo(
            name=name, source={"kind": "manifest", "locator": "requirements.txt"}
        )
        for name in ("pandas", "scipy", "pillow")
    ]
    doc = PaperReport(
        paper=PaperMetadata(title="Synthetic shape study"),
        selected_repo_url=REPO,
        repo_candidates=[
            RepoCandidate(url=REPO, notes="排序分 4.321｜论文中提供了实现")
        ],
        repo_inspection=RepoInspectionResult(repo_url=REPO, dependencies=deps),
        experiment_comparison=ExperimentComparison(),
    )
    before = doc.model_dump_json()
    reading.WorkbenchRenderer(True).render(doc, tmp_path)
    assert doc.model_dump_json() == before
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    word = Document(tmp_path / "report.docx")
    text = "\n".join(
        [p.text for p in word.paragraphs]
        + [c.text for table in word.tables for row in table.rows for c in row.cells]
    )
    for s in (text, md):
        assert "仓库声明 3 项依赖" in s
        assert "暂无可对照的参数条目" in s
        assert "排序分" not in s and "汇总依赖 0" not in s
        assert "参数对照结果：已提供" not in s
        assert "代码来源" in s and all(d.name not in s for d in deps)


def test_data_only_when_verified_unique_and_never_replaces_existing(tmp_path):
    repo = tmp_path / "repo"
    dataset = repo / "data"
    dataset.mkdir(parents=True)
    plan = ReproductionPlan.model_validate(_plan())
    option = plan.experiment_candidates[1]
    mode = option.dataset_plan
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    request = SimpleNamespace(
        target_relative_path="dataset/B.csv",
        expected_files=[],
        source_url=None,
        expected_sha256=None,
    )
    selected = plan.model_copy(update={"dataset": option.dataset, "dataset_plan": mode})
    assert experiments.scan_data(repo, mode)["state"] == "missing"
    assert experiments.scan_data(repo, None)["state"] == "unknown"
    (dataset / "B.csv").write_bytes(b"measured-data")
    assert experiments.scan_data(repo, mode)["state"] == "found"
    assert experiments.overview(plan, repo)["A"]["data"]["state"] == "missing"
    request.expected_sha256 = "a" * 64
    assert experiments.reuse_data(repo, workspace, selected, request) == 0
    request.expected_sha256 = hashlib.sha256(b"measured-data").hexdigest()
    assert experiments.reuse_data(repo, workspace, selected, request) == 1
    target = workspace / "dataset" / "B.csv"
    assert target.read_bytes() == b"measured-data"
    target.write_bytes(b"existing")
    assert experiments.reuse_data(repo, workspace, selected, request) == 0
    assert target.read_bytes() == b"existing"
    (repo / "B.csv").write_bytes(b"other")
    assert experiments.scan_data(repo, mode)["state"] == "unknown"


def test_different_experiment_goals():
    raw = _plan()
    first, second = raw["experiment_candidates"]
    first["experiment_name"] = "Scene classification"
    first["metric"]["name"] = "Accuracy"
    second["experiment_name"] = "Ablation of context"
    second["metric"]["name"] = "MAE"
    data = experiments.overview(ReproductionPlan.model_validate(raw))
    assert data["A"]["group"] == "分类" and data["B"]["group"] == "组件消融"
    assert "越小" in data["B"]["metric_help"]
    assert data["A"]["data"]["state"] == "unknown"


def test_nested_manifests_are_evidence_not_environment_requirements(tmp_path):
    repository = tmp_path / "repository"
    folder = repository / "examples" / "variation" / "core"
    folder.mkdir(parents=True)
    (folder / "requirements.txt").write_text(
        "one-example-only==4.5\n", encoding="utf-8"
    )
    info = reading.StudyInspector().inspect(repo_url=REPO, repository_path=repository)
    assert not info.dependencies
    manifest = "examples/variation/core/requirements.txt"
    assert [item.path for item in info.manifests] == [manifest]
    doc = PaperReport(
        paper=PaperMetadata(title="Study"), repo_inspection=info, selected_repo_url=REPO
    )
    result = tmp_path / "report"
    reading.WorkbenchRenderer(True).render(doc, result)
    word = Document(result / "report.docx")
    text = "\n".join(
        [p.text for p in word.paragraphs]
        + [
            cell.text
            for table in word.tables
            for row in table.rows
            for cell in row.cells
        ]
    )
    for content in (text, (result / "report.md").read_text(encoding="utf8")):
        assert "未提取到具体依赖项" in content
        assert "已定位 1 份环境清单" in content and manifest not in content
        assert "one-example-only" not in content and "0 项依赖" not in content


@pytest.mark.parametrize("answer", ["entry", "skip_entry"])
def test_entry_choice_keeps_directory_and_pipeline(answer):
    calls = []

    def choose(*args, **kw):
        calls.append(kw)
        return {"action": answer, "value": "1"}

    spec = SimpleNamespace(
        command_candidates=[["python", "train.py"], ["python", "run.py"]],
        candidate_subdirs=["src", "other"],
        candidate_pipelines=[None, SimpleNamespace(source="documented steps")],
        experiment_command=None,
        experiment_subdir=".",
        warnings=[],
    )
    experiments.choose_command(SimpleNamespace(ask=choose), spec)
    assert calls[0]["options"] == ["0", "1"]
    if answer == "entry":
        assert (
            spec.experiment_command == ["python", "run.py"]
            and spec.experiment_subdir == "other"
        )
        assert spec.pipeline.source == "documented steps"
    else:
        assert not spec.experiment_command
