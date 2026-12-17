from __future__ import annotations

from pathlib import Path

from app.models import PaperMetadata
from app.repo_discovery import GitHubRepoDiscovery
from app.repo_discovery.github import GitHubRepository
from app.repo_discovery.ranking import rank_repository


def _paper() -> PaperMetadata:
    return PaperMetadata(
        title="Are Transformers Effective for Time Series Forecasting?",
        authors=["Ailing Zeng", "Muxi Chen", "Lei Zhang", "Qiang Xu"],
    )


def _code_repo() -> GitHubRepository:
    return GitHubRepository(
        html_url="https://github.com/cure-lab/LTSF-Linear",
        owner="cure-lab",
        name="LTSF-Linear",
        full_name="cure-lab/LTSF-Linear",
        description=(
            "Official implementation of Are Transformers Effective for "
            "Time Series Forecasting?"
        ),
        stars=100,
    )


def _dataset_repo() -> GitHubRepository:
    return GitHubRepository(
        html_url="https://github.com/zhouhaoyi/ETDataset",
        owner="zhouhaoyi",
        name="ETDataset",
        full_name="zhouhaoyi/ETDataset",
        description="Electricity Transformer Dataset (ETDataset)",
        stars=100,
    )


def test_code_repo_with_official_metadata_outranks_explicit_dataset_repo() -> None:
    paper = _paper()
    code_rank = rank_repository(
        paper,
        _code_repo(),
        explicit_in_paper=False,
    )
    dataset_rank = rank_repository(
        paper,
        _dataset_repo(),
        explicit_in_paper=True,
    )

    assert code_rank.ranking_score > dataset_rank.ranking_score
    assert code_rank.status.value == "likely_official"
    assert dataset_rank.status.value == "unknown"


def test_explicit_matching_code_repo_is_official() -> None:
    rank = rank_repository(
        _paper(),
        _code_repo(),
        explicit_in_paper=True,
    )

    assert rank.status.value == "official"
    assert rank.ranking_score > 1.0
    assert any("matches paper title" in reason for reason in rank.reasons)


class _FakeDiscoveryClient:
    def get_repository(self, owner: str, name: str) -> GitHubRepository:
        assert (owner, name) == ("zhouhaoyi", "ETDataset")
        return _dataset_repo()

    def search_repositories(
        self,
        query: str,
        *,
        limit: int = 10,
    ) -> list[GitHubRepository]:
        return [_code_repo()]


def test_discover_sorts_matching_code_repo_above_explicit_dataset_repo(
    tmp_path: Path,
) -> None:
    discovery = GitHubRepoDiscovery(
        client=_FakeDiscoveryClient(),
        repository_root=tmp_path,
    )
    candidates = discovery.discover(
        paper=_paper(),
        paper_text=(
            "Paper title: Are Transformers Effective for Time Series Forecasting?\n"
            "Dataset: https://github.com/zhouhaoyi/ETDataset"
        ),
    )

    assert candidates[0].url == "https://github.com/cure-lab/LTSF-Linear"
    assert candidates[1].url == "https://github.com/zhouhaoyi/ETDataset"
    assert candidates[0].official_status == "likely_official"
    assert candidates[1].official_status == "unknown"