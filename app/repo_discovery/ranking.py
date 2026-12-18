"""Evidence-based scoring and classification of repository candidates."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

from app.models import PaperMetadata, RepoOfficialStatus
from app.repo_discovery.github import GitHubRepository

_STOP_WORDS = {
    "a",
    "an",
    "and",
    "for",
    "from",
    "in",
    "of",
    "on",
    "the",
    "to",
    "using",
    "via",
    "with",
}
_OFFICIAL_MARKERS = (
    "official implementation",
    "official code",
    "official repository",
    "authors' implementation",
    "author implementation",
)
_THIRD_PARTY_MARKERS = (
    "unofficial",
    "reimplementation",
    "re-implementation",
    "reproduction",
    "replication",
    "paper reproduction",
)


@dataclass(frozen=True, slots=True)
class RankedRepository:
    repository: GitHubRepository
    status: RepoOfficialStatus
    confidence: float
    title_similarity: float
    author_match: bool
    ranking_score: float
    reasons: tuple[str, ...]


def _normalise(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def _tokens(value: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", value.casefold())
    return {word for word in words if len(word) > 1 and word not in _STOP_WORDS}


def title_similarity(title: str, repository: GitHubRepository) -> float:
    paper_tokens = _tokens(title)
    repo_tokens = _tokens(
        " ".join((repository.name, repository.description, " ".join(repository.topics)))
    )
    if not paper_tokens or not repo_tokens:
        return 0.0
    overlap = len(paper_tokens & repo_tokens)
    coverage = overlap / len(paper_tokens)
    jaccard = overlap / len(paper_tokens | repo_tokens)
    exact_name = _normalise(title) == _normalise(repository.name)
    return min(1.0, 0.65 * coverage + 0.25 * jaccard + (0.1 if exact_name else 0.0))


def owner_matches_authors(owner: str, authors: list[str]) -> bool:
    normalised_owner = _normalise(owner)
    if not normalised_owner:
        return False
    for author in authors:
        parts = [_normalise(part) for part in re.findall(r"[\w'-]+", author)]
        parts = [part for part in parts if part]
        if not parts:
            continue
        candidates = {"".join(parts), parts[-1]}
        if len(parts) > 1:
            candidates.add(parts[0] + parts[-1])
            candidates.add(parts[-1] + parts[0])
        if any(
            candidate
            and (
                candidate == normalised_owner
                or (len(candidate) >= 4 and candidate in normalised_owner)
            )
            for candidate in candidates
        ):
            return True
    return False


def _matches_method(title: str, name: str) -> bool:
    """Acronyms help corroborate a paper link but cannot establish ownership."""
    words = [w for w in re.findall(r"[a-z0-9]+", title.casefold()) if w not in _STOP_WORDS]
    short = _normalise(name)
    if not 3 <= len(short) <= 12:
        return False
    initials = "".join(w[0] for w in words)
    named_method = (
        _normalise(title.split(":", 1)[0]) == short
        or any(word.casefold() == short and (word.isupper() or any(c.isdigit() for c in word))
               for word in re.findall(r"[A-Za-z0-9]+", title))
    )
    return named_method or short == initials or (
        bool(words) and words[-1] in {"network", "networks", "model", "models"}
        and short == initials[:-1]
    )


def _resource_type(repository: GitHubRepository) -> str | None:
    name = repository.name.casefold()
    description = repository.description.casefold()
    if (name.startswith(("awesome", "must-read")) or name.endswith(("papers", "paper-list"))
            or re.search(r"\b(?:curated list|collection of papers|paper reading list)\b", description)):
        return "论文或资源合集"
    if name.endswith(("dataset", "datasets")) or re.match(r"(?:a |the )?dataset (?:of|for)\b", description):
        return "数据集"
    if re.search(r"\b(?:library|framework|toolkit|platform) (?:for|of|to)\b", description):
        return "通用框架或工具库"
    return None


def readme_implementation(title: str, readme: str) -> str:
    """Require an implementation statement near the title, not just a citation."""
    intro = re.split(r"(?im)^#+\s*(?:references|citation|bibliography)\b", readme)[0]
    words = " ".join(re.findall(r"[a-z0-9]+", title.casefold()))
    if len(words) < 8:
        return ""
    for paragraph in re.split(r"\n\s*\n", intro):
        paragraph = paragraph.strip()[:500]
        cleaned = " ".join(re.findall(r"[a-z0-9]+", paragraph.casefold()))
        pos = cleaned.find(words)
        if pos >= 0:
            context = cleaned[max(0, pos-120):pos+len(words)+90]
            if re.search(r"\b(?:implementation|reimplementation|source code|code for)\b", context):
                return paragraph
    return ""


def rank_repository(
    paper: PaperMetadata,
    repository: GitHubRepository,
    *,
    explicit_in_paper: bool = False,
    link_role: str = "",
    suggested: bool = False,
    readme_claim: str = "",
) -> RankedRepository:
    """Classify a repository using conservative, explainable heuristics."""
    similarity = title_similarity(paper.title, repository)
    author_match = owner_matches_authors(repository.owner, paper.authors)
    searchable = " ".join(
        (
            repository.name,
            repository.description,
            repository.homepage,
            readme_claim,
            " ".join(repository.topics),
        )
    ).casefold()
    official_marker = any(marker in searchable for marker in _OFFICIAL_MARKERS)
    third_party_marker = any(marker in searchable for marker in _THIRD_PARTY_MARKERS)
    third_party = third_party_marker or repository.fork
    if third_party:
        official_marker = False
    method = _matches_method(paper.title, repository.name)
    resource = _resource_type(repository)
    code_link = explicit_in_paper and link_role == "code"
    if link_role == "support":
        resource = "论文引用的辅助资源"
    elif resource == "通用框架或工具库" and code_link and (method or author_match or official_marker):
        resource = None
    matched = similarity >= 0.25 or official_marker or author_match or bool(readme_claim)
    explicit_code_match = explicit_in_paper and not resource and (code_link or matched)
    reasons: list[str] = []

    ranking_score = 0.65 * similarity
    if explicit_in_paper and not resource and not third_party:
        ranking_score += 0.35
        if author_match:
            ranking_score += 0.15
            reasons.append("仓库所有者与作者名匹配")
    if resource:
        ranking_score -= 0.55
        reasons.append(f"疑似{resource}，降低优先级")
    elif code_link and not third_party:
        ranking_score += 0.75
        reasons.append("论文将此链接标为代码或实现")
    elif explicit_in_paper:
        reasons.append("论文中出现该链接")
    if method and not resource:
        ranking_score += 0.25
        reasons.append("仓库名匹配论文方法名或标题缩写")
    if suggested and explicit_in_paper and not resource and not third_party:
        ranking_score += 0.08
        reasons.append("DSH 建议与论文链接一致")
    if readme_claim and not resource:
        ranking_score += 0.32
        reasons.append("仓库 README 声明实现了该论文")
    if official_marker and (similarity >= 0.25 or readme_claim or method):
        ranking_score += 0.30
    if author_match and similarity >= 0.35 and not explicit_in_paper:
        ranking_score += 0.15
    if third_party:
        ranking_score -= 0.35
    if repository.archived:
        ranking_score -= 0.08

    if third_party:
        status = RepoOfficialStatus.THIRD_PARTY
        confidence = 0.82 if third_party_marker else 0.72
        reasons.append(
            "仓库声明为第三方复现"
            if third_party_marker
            else "仓库为 Fork"
        )
    elif resource:
        status = RepoOfficialStatus.UNKNOWN
        confidence = min(0.5, 0.18 + 0.3 * similarity)
    elif explicit_code_match:
        status = RepoOfficialStatus.OFFICIAL
        confidence = min(0.99, 0.92 + 0.06 * similarity)
        if not code_link:
            reasons.append("论文链接与标题或作者信息相符")
    elif explicit_in_paper and method:
        status = RepoOfficialStatus.LIKELY_OFFICIAL
        confidence = 0.78
    elif explicit_in_paper:
        status = RepoOfficialStatus.UNKNOWN
        confidence = min(0.75, 0.5 + 0.3 * similarity)
        reasons.append("缺少该链接对应论文实现的证据")
    elif official_marker and (similarity >= 0.25 or readme_claim or method):
        status = RepoOfficialStatus.LIKELY_OFFICIAL
        confidence = min(0.92, 0.84 + 0.08 * similarity)
        reasons.append("仓库声明为官方实现")
    elif author_match and similarity >= 0.35:
        status = RepoOfficialStatus.LIKELY_OFFICIAL
        confidence = min(0.92, 0.68 + 0.24 * similarity)
        reasons.append("仓库所有者与作者名匹配")
    else:
        status = RepoOfficialStatus.UNKNOWN
        confidence = min(0.74, 0.18 + 0.5 * similarity)

    if similarity > 0:
        reasons.append(f"标题相似度 {similarity:.2f}")
    if repository.archived:
        confidence = max(0.0, confidence - 0.08)
        reasons.append("仓库已归档")
    if repository.stars > 0:
        # Stars are a weak tie-breaker, never evidence of official ownership.
        confidence = min(
            0.99, confidence + min(0.025, math.log10(repository.stars + 1) / 160)
        )

    return RankedRepository(
        repository=repository,
        status=status,
        confidence=round(confidence, 4),
        title_similarity=similarity,
        author_match=author_match,
        ranking_score=round(ranking_score, 4),
        reasons=tuple(reasons),
    )
