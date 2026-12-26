"""Portable builds must not collect local tasks, configuration or script wrappers."""

from pathlib import PurePosixPath

import pytest

from app.studio.portable import build, launch


def test_project_allowlist():
    for name in (
        "app/prompts/base_rules.md",
        "app/prompts/repair_runtime.md",
        "app/reproduction/metrics.py",
        "scripts/run_paper.py",
        "app/studio/provision/windows/detect.py",
        "app/studio/provision/model_support/service.py",
        "app/studio/provision/model_support/compat.py",
        "app/studio/evaluation/materials.py",
        "app/studio/web/index.html",
        "app/studio/web/mark.svg",
    ):
        assert build.core_file(name) != build.studio_file(name)
    for name in (
        "artifacts/evaluation/papers/paper.pdf",
        "artifacts/evaluation/archives/team.zip",
        "artifacts/studio/task/state.json",
        "artifacts/dsh-home-sdk/profile.json",
        "scripts/setup_runtime.ps1",
        "scripts/setup_dsh.ps1",
        "app/studio/provision/model_support/configure.ps1",
        "app/studio/provision/model_support/store.ps1",
        "scripts/download.py",
        "app/studio/browser_check.py",
        "app/studio/evaluation/test_external.py",
        "app/studio/portable/build.py",
        "app/studio/web/debug.log",
        "app/prompts/private.md",
        "app/private.py",
        "app/../private.py",
        ".env",
    ):
        assert not build.studio_file(name) and not build.core_file(name)


def test_installed_wheel_allowlist():
    for name in (
        "certifi/cacert.pem",
        "pymupdf/_mupdf.pyd",
        "docx/templates/default.docx",
        "package-0.1.dist-info/licenses/LICENSE",
    ):
        assert build.wheel_entry(PurePosixPath(name))
    for name in (
        "../../Scripts/httpx.exe",
        "site.pth",
        "pymupdf/layout/resources/model.onnx",
        "pymupdf/debug.log",
        "module/__pycache__/name.pyc",
        "module/tests/test_main.py",
        "package-0.1.dist-info/direct_url.json",
        "package-0.1.dist-info/RECORD",
        "certifi/client-key.pem",
    ):
        assert not build.wheel_entry(PurePosixPath(name))


def test_corrupt_cached_interpreter_rejected(tmp_path):
    cache = tmp_path / build.PYTHON
    cache.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="SHA-256"):
        build.checked_python(cache)
    assert list(tmp_path.iterdir()) == [cache]


def test_no_prior_tasks_enter_build(tmp_path):
    build.copy_project(tmp_path, None)
    assert (tmp_path / "app/studio/server.py").is_file()
    assert not (tmp_path / "app/studio/portable").exists()
    assert (tmp_path / "artifacts/evaluation").is_dir()
    assert not any(p.is_file() for p in (tmp_path / "artifacts").rglob("*"))
    assert b"runtime\\python.exe" in (tmp_path / "Start.cmd").read_bytes()
    with pytest.raises(RuntimeError, match="msvcp140"):
        launch.check_folder(tmp_path)


def test_unwritable_folder_has_localized_error(tmp_path, monkeypatch):
    for name in (
        "app/studio/web/index.html",
        "app/studio/web/app.js",
        "app/prompts/base_rules.md",
        "scripts/run_paper.py",
        "runtime/msvcp140.dll",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    launch.check_folder(tmp_path)
    assert not list((tmp_path / "artifacts/studio").iterdir())

    def denied(*args, **kwargs):
        raise PermissionError()

    monkeypatch.setattr(launch.tempfile, "TemporaryFile", denied)
    with pytest.raises(RuntimeError, match="写入权限"):
        launch.check_folder(tmp_path)


def test_existing_release_preserved(tmp_path, monkeypatch):
    monkeypatch.setattr(build.sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.setattr(build.sys, "version_info", (3, 12, 10))
    old = tmp_path / "Paper2Run"
    old.mkdir()
    existing = old / "task.txt"
    existing.write_text("old")
    with pytest.raises(ValueError, match="已存在"):
        build.build("Paper2Run", None, tmp_path)
    with pytest.raises(ValueError, match="名称"):
        build.build("../outside", None, tmp_path)
    assert existing.read_text() == "old"
