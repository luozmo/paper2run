from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.models import PaperMetadata
from app.repo_discovery import GitHubRepoDiscovery
from app.repo_discovery.github import GitHubApiError, GitHubClient, GitHubRepository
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
    assert any("论文链接与标题" in reason for reason in rank.reasons)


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


def _repo(name: str, description: str = "", **kw) -> GitHubRepository:
    return GitHubRepository.from_api(dict(full_name=name, description=description, **kw))


class _Offline:
    def __init__(self, *repos):
        self.repos = repos

    def get_repository(self, owner, name):
        raise GitHubApiError("direct lookup unavailable")

    def search_repositories(self, query, *, limit):
        return self.repos


def test_footnote_outranks_library_even_without_github_metadata():
    paper = PaperMetadata(title="Simplifying Graph Convolutional Networks")
    url = "https://github.com/Tiiiger/SGC"
    client = _Offline(
        _repo("org/gnn", "Graph Neural Networks with Graph Convolutional Layers"),
        _repo("org/awesome-graph", paper.title),
        _repo("org/lib", f"Library for {paper.title}"),
    )
    text = f"The code is available on Github1.\n2. Method\nOther text.\n1{url}"
    results = GitHubRepoDiscovery(client=client, suggested_url=url).discover(
        paper=paper, paper_text=text,
    )
    first = results[0]
    assert first.url == url and first.official_status == "official"
    assert first.confidence >= 0.9
    assert "缩写" in first.notes and "DSH" in first.notes
    assert any("Github1" in (e.quote or "") for e in first.evidence)
    assert results[1].name == "gnn"


def test_context_does_not_leak_to_other_urls_or_follow_wrong_suggestion():
    paper = PaperMetadata(title="Deep Graph Infomax")
    data = "https://github.com/team/DGI"
    code = "https://github.com/team/experiment"
    discovery = GitHubRepoDiscovery(client=_Offline(), suggested_url=data)
    results = discovery.discover(
        paper=paper,
        paper_text=f"2Code to reproduce our experiments is available at {code}. Dataset: {data}",
    )
    assert results[0].url == code
    assert results[1].official_status == "unknown"
    assert "辅助资源" in results[1].notes and "DSH" not in results[1].notes


def test_dsh_suggestion_cannot_inject_an_unsupported_repo():
    discovery = GitHubRepoDiscovery(client=_Offline(_code_repo()), suggested_url="https://github.com/x/other")
    candidates = discovery.discover(paper=_paper(), paper_text="No link here.")
    assert [c.url for c in candidates] == [_code_repo().html_url]
    assert "DSH" not in candidates[0].notes


def test_generic_title_word_and_wrong_footnote_do_not_establish_ownership():
    paper = PaperMetadata(title="Simplifying Graph Convolutional Networks")
    text = "Our code is on GitHub1. Other methods.\n2https://github.com/team/graph"
    result = GitHubRepoDiscovery(client=_Offline()).discover(paper=paper, paper_text=text)
    assert result[0].official_status == "unknown"
    assert "缩写" not in result[0].notes


def test_prefixed_code_footnote_and_paper_specific_framework():
    paper = PaperMetadata(title="Deep Graph Infomax")
    url = "https://github.com/author/DGI"
    repo = _repo("author/DGI", "A framework for learning representations")
    result = GitHubRepoDiscovery(client=_Offline(repo)).discover(
        paper=paper, paper_text=f"2Code to reproduce our experiments is available at {url}.",
    )
    assert result[0].official_status == "official"
    assert "代码或实现" in result[0].notes


@pytest.mark.parametrize("extra", [{"fork": True}, {"description": "Unofficial implementation"}])
def test_search_can_restore_missing_metadata_and_detect_third_party(extra):
    repo = _repo("someone/SGC", **extra)
    results = GitHubRepoDiscovery(client=_Offline(repo)).discover(
        paper=PaperMetadata(title="Simplifying Graph Convolutional Networks"),
        paper_text=f"Our code is available at {repo.html_url}",
    )
    assert results[0].official_status == "third_party"


def test_readme_disambiguation_ignores_citations_and_limits_requests():
    calls = []
    class Client(_Offline):
        def readme_intro(self, owner, name):
            calls.append(name)
            if name == "first":
                return "## References\nOfficial implementation of " + _paper().title
            return "Official implementation of " + _paper().title

    client = Client(*[_repo("team/" + name, "Time series forecasting") for name in ("first", "second", "third")])
    results = GitHubRepoDiscovery(client=client).discover(paper=_paper(), paper_text="")
    assert len(calls) == 2
    assert results[0].name == "second" and results[0].official_status == "likely_official"
    assert any(e.locator == "GitHub README" for e in results[0].evidence)


def test_readme_is_bounded_and_missing_readme_is_optional():
    def handle(request):
        if request.url.path.endswith("/readme"):
            if "long" in request.url.path:
                return httpx.Response(200, content=b"x" * 30000)
            return httpx.Response(404)
        return httpx.Response(200, json={"items": [{"full_name": "team/forecasting"}]})

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handle)) as http:
        client = GitHubClient(http_client=http)
        assert len(client.readme_intro("team", "long")) == 8192
        results = GitHubRepoDiscovery(client=client).discover(paper=_paper(), paper_text="")
        assert results[0].name == "forecasting"
