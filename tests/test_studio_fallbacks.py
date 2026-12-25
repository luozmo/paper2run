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
from app.studio.provision.model_support import runtime

CASE = CASES[0]


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(sources, "time", SimpleNamespace(sleep=Mock()))
    for module, name in (
        (httpx, "get"),
        (httpx, "stream"),
        (runtime.subprocess, "run"),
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


@pytest.fixture
def installation(tmp_path, monkeypatch):
    installer = tmp_path / "system" / "powershell" / "v1.0" / "powershell.exe"
    installer.parent.mkdir(parents=True)
    installer.touch()
    root = tmp_path / "model"
    root.mkdir()
    (root / "runtime.txt").write_text("runtime-000000000000", encoding="ascii")
    monkeypatch.setattr(runtime, "architecture", lambda: "x64")
    monkeypatch.setattr(runtime, "powershell", lambda: installer)
    monkeypatch.setattr(runtime, "available", lambda _: runtime.MIN_FREE)
    monkeypatch.setattr(runtime, "os", SimpleNamespace(name="nt", pathsep=";"))
    monkeypatch.setattr(
        runtime, "versions", lambda _: (runtime.NODE_VERSION, runtime.DSH_VERSION)
    )
    monkeypatch.setattr(runtime, "verify_sdk", Mock(return_value=True))
    data = archive(f"node-v{runtime.NODE_VERSION}-win-x64/node.exe")
    monkeypatch.setitem(runtime.NODE_SHA256, "x64", hashlib.sha256(data).hexdigest())
    stream = Mock(return_value=nullcontext(response(content=data)))
    monkeypatch.setattr(httpx, "stream", stream)
    return root


@pytest.mark.parametrize(
    "error,compatibility",
    [(b"ERR_PNPM_PEER_DEP_ISSUES", True), (b"ECONNRESET", False)],
)
def test_clean_retry_after_known_failure(
    installation, monkeypatch, error, compatibility
):
    log = Mock()
    old = runtime.active(installation)
    runner = Mock(
        side_effect=[
            SimpleNamespace(returncode=1, stdout=b"private " + error),
            SimpleNamespace(returncode=0, stdout=b""),
        ]
    )
    monkeypatch.setattr(runtime.subprocess, "run", runner)
    runtime.install(installation, log)
    first, second = runner.call_args_list
    assert first.kwargs["cwd"] != second.kwargs["cwd"]
    assert "PNPM_CONFIG_NODE_LINKER" not in first.kwargs["env"]
    assert second.kwargs["env"].get("PNPM_CONFIG_NODE_LINKER") == (
        "hoisted" if compatibility else None
    )
    assert runtime.DSH_VERSION in second.args[0]
    assert not any("private" in c.args[0] for c in log.call_args_list)
    assert any("重试一次" in c.args[0] for c in log.call_args_list)
    httpx.stream.assert_called_once()
    assert not httpx.stream.call_args.kwargs["trust_env"]
    assert not httpx.stream.call_args.kwargs["follow_redirects"]
    assert runtime.active(installation) != old
    runtime.verify_sdk.assert_called_once()


@pytest.mark.parametrize("error,attempts", [(b"ERESOLVE", 2), (b"ENOSPC", 1)])
def test_failed_repair_keeps_previous_runtime_and_verified_zip(
    installation, monkeypatch, error, attempts
):
    old = runtime.active(installation)
    runner = Mock(
        return_value=SimpleNamespace(returncode=1, stdout=error + b" private")
    )
    monkeypatch.setattr(runtime.subprocess, "run", runner)
    with pytest.raises(runtime.SetupError, match="重试|重新准备") as failure:
        runtime.install(installation, Mock())
    assert "private" not in str(failure.value)
    assert runner.call_count == attempts and runtime.active(installation) == old
    assert not list(installation.glob("runtime-*"))
    runtime.verify_sdk.assert_not_called()
    httpx.stream.assert_called_once()
    runner.return_value.returncode = 0
    httpx.stream.side_effect = AssertionError("cached Node should be reused")
    runtime.install(installation, Mock())
    assert runtime.active(installation) != old


def test_bad_node_cache_and_network_do_not_run_any_installer(installation, monkeypatch):
    path = installation / f"node-v{runtime.NODE_VERSION}-win-x64.zip"
    path.write_bytes(b"broken")
    stream = Mock(side_effect=httpx.ConnectError("private"))
    monkeypatch.setattr(httpx, "stream", stream)
    with pytest.raises(runtime.SetupError, match="nodejs.org") as error:
        runtime.install(installation, Mock())
    assert stream.call_count == 3 and "private" not in str(error.value)
    runtime.subprocess.run.assert_not_called()
    assert path.read_bytes() == b"broken"
    assert runtime.active(installation) == runtime.Runtime.under(
        installation / "runtime-000000000000"
    )


def test_mismatched_versions_block_publication_after_retry(installation, monkeypatch):
    old = runtime.active(installation)
    runner = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(runtime.subprocess, "run", runner)
    monkeypatch.setattr(runtime, "versions", lambda _: ("v24.9", "0.1.0"))
    with pytest.raises(runtime.SetupError, match="版本检查"):
        runtime.install(installation, Mock())
    assert runner.call_count == 2 and runtime.active(installation) == old
    assert runner.call_args.kwargs["env"]["PNPM_CONFIG_NODE_LINKER"] == "hoisted"
    runtime.verify_sdk.assert_not_called()
