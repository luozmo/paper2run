"""Offline tests for the pinned NDP CPU build inputs."""

import hashlib
import re
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.studio.evaluation import ndp_wheels as wheels
from app.studio import sources


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("unexpected network request")

    monkeypatch.setattr(httpx, "stream", blocked)
    monkeypatch.setattr(sources.time, "sleep", lambda _: None)


@pytest.fixture
def small(monkeypatch):
    data = b"wheel bytes"
    wheel = replace(
        wheels._WHEELS[0], size=len(data), digest=hashlib.sha256(data).hexdigest()
    )
    monkeypatch.setattr(wheels, "_WHEELS", (wheel,))
    return wheel, data


def respond(monkeypatch, status, content):
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        assert method == "GET"
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        calls.append(url)
        yield httpx.Response(
            status,
            content=content,
            request=httpx.Request(method, url),
            headers={"Location": "https://other.invalid/arbitrary.whl"},
        )

    monkeypatch.setattr(httpx, "stream", stream)
    return calls


def test_manifest_and_read_only_probe(tmp_path):
    cache = tmp_path / "cache"
    assert wheels.inspect_cache(cache) == {
        "count": 0,
        "total": 14,
        "bytes": 256_115_204,
        "missing_bytes": 256_115_204,
    }
    assert not cache.exists()
    assert len({item.filename for item in wheels._WHEELS}) == 14
    for item in wheels._WHEELS:
        name, version = item.requirement.split("==")
        assert item.filename.startswith(f"{name.replace('-', '_')}-{version}-")
        assert re.fullmatch(r"[0-9a-f]{64}", item.digest)
        if name in {"torch", "torchvision"}:
            assert item.url.startswith("https://download.pytorch.org/whl/cpu/")
            assert item.filename.endswith("+cpu-cp38-cp38-linux_x86_64.whl")
        else:
            assert item.url.startswith("https://files.pythonhosted.org/packages/")
        assert re.fullmatch(r"[\w.+-]+\.whl", item.filename)


def test_offline_dockerfile():
    recipe = wheels.dockerfile()
    assert recipe.startswith("FROM python:3.8.20-slim-bookworm\n")
    assert "--mount=type=bind,source=wheelhouse,target=/wheels,readonly" in recipe
    options = "--no-index --find-links=/wheels --only-binary=:all: --require-hashes"
    assert options in recipe
    assert "python -m pip check" in recipe
    assert "COPY wheelhouse" not in recipe
    assert recipe.endswith("WORKDIR /work\nUSER 10001:10001\n")


def test_verified_cache_is_hardlinked_without_extra_files(tmp_path, small):
    wheel, data = small
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / wheel.filename
    source.write_bytes(data)
    (cache / "unrelated.whl").write_bytes(b"ignore")
    assert wheels.inspect_cache(cache)["missing_bytes"] == 0
    log = []
    context = tmp_path / "context"
    wheels.prepare(cache, context, log.append)
    assert any(wheel.requirement in message for message in log)
    [linked] = (context / "wheelhouse").iterdir()
    assert linked.name == source.name and linked.samefile(source)
    assert (context / "requirements.lock").read_bytes() == (
        f"{wheel.requirement} --hash=sha256:{wheel.digest}\n".encode()
    )


@pytest.mark.parametrize("initial", [None, b"bad payload", b"short"])
def test_only_missing_or_corrupt_wheel_downloaded(tmp_path, monkeypatch, small, initial):
    wheel, data = small
    cache = tmp_path / "cache"
    context = tmp_path / "build"
    source = cache / wheel.filename
    if initial is not None:
        cache.mkdir()
        source.write_bytes(initial)
    assert wheels.inspect_cache(cache)["missing_bytes"] == wheel.size
    if initial is None:
        assert not source.exists()
    else:
        assert source.read_bytes() == initial
    calls = respond(monkeypatch, 200, data)
    wheels.prepare(cache, context, lambda _: None)
    assert source.read_bytes() == data
    assert wheels.inspect_cache(cache)["count"] == 1
    wheels.prepare(cache, tmp_path / "next", lambda _: None)
    assert calls == [wheel.url]


@pytest.mark.parametrize(
    "status,body",
    [(302, b"redirect"), (404, b"absent"), (200, b"bad payload"), (200, b"x" * 12)],
)
def test_rejected_response_leaves_cache_intact(
    tmp_path, monkeypatch, small, status, body
):
    wheel, _ = small
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / wheel.filename
    source.write_bytes(b"old")
    calls = respond(monkeypatch, status, body)
    context = tmp_path / "build"
    with pytest.raises(ValueError) as exc:
        wheels.prepare(cache, context, lambda _: None)
    assert calls and set(calls) == {wheel.url}
    assert wheel.requirement in str(exc.value)
    assert list(cache.iterdir()) == [source]
    assert source.read_bytes() == b"old"
    assert not (context / "requirements.lock").exists()


def test_copy_fallback(tmp_path, monkeypatch, small):
    def cross_device(*args):
        raise OSError("cross-device link")

    monkeypatch.setattr(Path, "hardlink_to", cross_device)
    wheel, data = small
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / wheel.filename
    source.write_bytes(data)
    context = tmp_path / "build"
    wheels.prepare(cache, context, lambda _: None)
    copied = context / "wheelhouse" / wheel.filename
    assert copied.read_bytes() == data
    assert not copied.samefile(source)


def test_changed_cache_cannot_publish_lock(tmp_path, small):
    wheel, data = small
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / wheel.filename
    source.write_bytes(data)
    context = tmp_path / "build"

    def changed(_):
        source.write_bytes(b"x" * len(data))

    with pytest.raises(sources.BadDownload):
        wheels.prepare(cache, context, changed)
    assert not (context / "requirements.lock").exists()


def test_redirected_cache_entry_is_not_read_or_replaced(tmp_path, monkeypatch, small):
    wheel, data = small
    cache = tmp_path / "cache"
    cache.mkdir()
    source = cache / wheel.filename
    source.write_bytes(data)
    resolve = Path.resolve

    def redirected(path, *args, **kwargs):
        if path == source:
            return tmp_path / "elsewhere"
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected)
    monkeypatch.setattr(wheels, "sha256", lambda _: pytest.fail("unexpected read"))
    assert wheels.inspect_cache(cache)["count"] == 0
    with pytest.raises(ValueError):
        wheels.prepare(cache, tmp_path / "build", lambda _: None)
    assert source.read_bytes() == data


@pytest.mark.parametrize("occupied", ["requirements.lock", "wheelhouse"])
def test_no_overwrite_of_existing_context(tmp_path, occupied):
    context = tmp_path / "build"
    context.mkdir()
    existing = context / occupied
    existing.write_bytes(b"original")
    with pytest.raises(ValueError):
        wheels.prepare(tmp_path / "cache", context, lambda _: None)
    assert existing.read_bytes() == b"original"
