"""Exercise recovery using synthetic archives and no real subprocesses or network."""

import hashlib
import io
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import httpx
import pytest

from app.studio import sources
from app.studio.evaluation.cases import CASES

CASE = CASES[0]


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(sources, "time", SimpleNamespace(sleep=Mock()))
    for module, name in (
        (httpx, "get"),
        (httpx, "stream"),
    ):
        monkeypatch.setattr(module, name, Mock(side_effect=AssertionError(name)))


def response(status=200, content=None, **kwargs):
    request = httpx.Request("GET", "https://example.org/")
    return httpx.Response(status, content=content, request=request, **kwargs)


def archive(path, content=b"sample"):
    data = io.BytesIO()
    with ZipFile(data, "w") as bundle:
        bundle.writestr(path, content)
    return data.getvalue()


def _zip(commit=CASE.commit):
    return archive(f"{CASE.repository.split('/')[1]}-{commit}/README.md")


def test_sample_retries_transient_errors_then_reuses_checked_cache(
    tmp_path, monkeypatch
):
    data = b"paper-contents"
    expected = hashlib.sha256(data).hexdigest()
    stream = Mock(
        side_effect=[
            httpx.ReadTimeout("private"),
            nullcontext(response(503)),
            nullcontext(response(content=data)),
        ]
    )
    monkeypatch.setattr(httpx, "stream", stream)
    for _ in range(2):
        sources.fetch(CASE.paper_url, CASE.pdf(tmp_path), expected=expected)
    assert stream.call_count == 3 and sources.time.sleep.call_count == 2
    assert CASE.pdf(tmp_path).read_bytes() == data


@pytest.mark.parametrize(
    "status,headers,expected",
    [(404, {}, "公开版本"), (429, {"Retry-After": "300"}, "限制")],
)
def test_no_retry_on_missing_version_or_server_cooldown(
    tmp_path, monkeypatch, status, headers, expected
):
    stream = Mock(return_value=nullcontext(response(status, headers=headers)))
    monkeypatch.setattr(httpx, "stream", stream)
    with pytest.raises(ValueError, match=expected):
        sources.fetch(CASE.paper_url, CASE.pdf(tmp_path), expected=CASE.pdf_hash)
    stream.assert_called_once()
    sources.time.sleep.assert_not_called()
    assert not CASE.pdf(tmp_path).exists()


def test_recover_broken_zip_only_after_correct_version_arrives(tmp_path, monkeypatch):
    bad = b"cached error page"
    path = CASE.archive(tmp_path)
    path.parent.mkdir()
    path.write_bytes(bad)
    stream = Mock(
        side_effect=[
            nullcontext(response(content=b"not a zip")),
            nullcontext(response(content=_zip("d" * 40))),
            nullcontext(response(content=_zip())),
        ]
    )
    monkeypatch.setattr(httpx, "stream", stream)
    for job in ("one", "two"):
        folder = sources.materialize(tmp_path / job, CASE, tmp_path)
        assert (folder / "README.md").read_bytes() == b"sample"
    assert stream.call_count == 3 and path.read_bytes() != bad
    assert all(call.args[1].endswith(CASE.commit) for call in stream.call_args_list)


def test_repeated_damaged_zip_leaves_cache_and_job_recoverable(tmp_path, monkeypatch):
    cache = CASE.archive(tmp_path)
    cache.parent.mkdir()
    cache.write_bytes(b"original")
    stream = Mock(side_effect=lambda *_a, **_k: nullcontext(response(content=b"bad")))
    monkeypatch.setattr(httpx, "stream", stream)
    with pytest.raises(ValueError, match="重试"):
        sources.materialize(tmp_path / "repo", CASE, tmp_path)
    assert stream.call_count == 3 and cache.read_bytes() == b"original"
    assert list(cache.parent.iterdir()) == [cache]
    assert not list((tmp_path / "repo").iterdir())


def test_repair_empty_checkout_without_overwriting_it(tmp_path):
    cache = CASE.archive(tmp_path)
    cache.parent.mkdir()
    cache.write_bytes(_zip())
    root = tmp_path / "repo"
    original = root / f"{CASE.repository.replace('/', '--')}-{CASE.commit[:12]}"
    original.mkdir(parents=True)
    repaired = sources.materialize(root, CASE, tmp_path)
    assert not list(original.iterdir())
    assert repaired.parent == root and (repaired / "README.md").is_file()
    assert sources.materialize(root, CASE, tmp_path) == repaired
    httpx.stream.assert_not_called()


def test_download_limit_is_final_and_preserves_previous_file(tmp_path, monkeypatch):
    cache = tmp_path / "paper.pdf"
    cache.write_bytes(b"old")
    stream = Mock(return_value=nullcontext(response(content=b"large")))
    monkeypatch.setattr(httpx, "stream", stream)
    with pytest.raises(ValueError, match="限制"):
        sources.fetch(CASE.paper_url, cache, limit=4)
    stream.assert_called_once()
    assert list(tmp_path.iterdir()) == [cache] and cache.read_bytes() == b"old"


def test_offline_cache_is_scoped_to_repository_and_preserves_pin(tmp_path, monkeypatch):
    log = Mock()
    head = Mock(return_value=response(json={"sha": CASE.commit}))
    stream = Mock(return_value=nullcontext(response(content=_zip())))
    monkeypatch.setattr(httpx, "get", head)
    monkeypatch.setattr(httpx, "stream", stream)
    first = sources.archive_source(tmp_path, CASE.repo_url, progress=log)
    head.side_effect = httpx.ConnectError("private")
    assert sources.archive_source(tmp_path, CASE.repo_url, progress=log) == first
    assert "复用" in log.call_args.args[1] and CASE.commit[:12] in log.call_args.args[1]
    with pytest.raises(RuntimeError, match="没有可复用") as error:
        sources.archive_source(tmp_path, "https://github.com/other/ndp", progress=log)
    assert "private" not in str(error.value)
    stream.assert_called_once()
    head.side_effect = None
    head.return_value = response(json={"sha": "c" * 40})
    stream.side_effect = httpx.ConnectError("private")
    with pytest.raises(RuntimeError, match="重试"):
        sources.archive_source(tmp_path, CASE.repo_url, progress=log)
    assert (first / "README.md").is_file()
    assert stream.call_count == 4
