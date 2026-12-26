"""No real accounts, service requests or system installations."""

from __future__ import annotations

import json
import os
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app import config
from app.studio.provision import model
from app.studio.provision.model_support import diagnosis, runtime


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    root = tmp_path / "local" / "model"
    monkeypatch.setattr(model, "_root", lambda: root)
    monkeypatch.setattr(config, "ARTIFACTS_DIR", tmp_path / "portable" / "artifacts")
    monkeypatch.setattr(config, "NODE_BIN", tmp_path / "legacy" / "node.exe")
    monkeypatch.setattr(config, "DSH_BIN", tmp_path / "legacy" / "dsh.cmd")
    monkeypatch.setattr(config, "DSH_HOME", tmp_path / "legacy" / "home")
    monkeypatch.setattr(config, "DSH_PROVIDER", "deepseek-official")
    monkeypatch.setattr(httpx, "stream", Mock(side_effect=AssertionError("no network")))
    return root


def facts():
    return {
        "model_ready": True,
        "docker_cli": True,
        "engine_ready": False,
        "restart_required": False,
        "last_action": "check_docker",
        "issue": "unavailable",
        "available_actions": ["start_docker", "verify"],
    }


def mark(home):
    home.mkdir(parents=True, exist_ok=True)
    (home / ".studio-managed").touch()
    (home / ".credentials.yaml").write_bytes(bytes(80))


def test_missing_offline_and_unused_environment(monkeypatch, sandbox):
    monkeypatch.setattr(runtime.subprocess, "run", Mock(side_effect=AssertionError))
    state = model.probe()
    assert state["ready"] is False
    assert state["credentials_ready"] is False
    assert "verify" in state["actions"]
    assert not sandbox.exists()
    assert not model.perform("verify", lambda _: None)["ok"]
    with pytest.raises(ValueError):
        model.perform("unknown", lambda _: None)


def test_versions_are_not_untrusted_cli_output(tmp_path, monkeypatch):
    binary = tmp_path / "dsh.cmd"
    binary.touch()
    runner = Mock(
        return_value=SimpleNamespace(returncode=0, stdout=b"untrusted-text\n")
    )
    monkeypatch.setattr(runtime.subprocess, "run", runner)
    assert runtime._version(binary, tmp_path, tmp_path) == ""
    runner.return_value.stdout = b"v24.24.0\n"
    assert runtime._version(binary, tmp_path, tmp_path) == "24.24.0"
    assert not runtime.compatible("24.8.0", runtime.DSH_VERSION)
    assert not runtime.compatible("24.24.0", "0.1.0")
    assert runtime.compatible("24.24.0", runtime.DSH_VERSION)
    assert not {
        "DEEPSEEK_API_KEY",
        "GITHUB_TOKEN",
        "NODE_OPTIONS",
        "HTTP_PROXY",
    }.intersection(runner.call_args.kwargs["env"])
    assert runner.call_args.kwargs["stderr"] is subprocess.DEVNULL


def test_legacy_metadata_without_opening_file(monkeypatch, sandbox):
    mark(config.DSH_HOME)
    monkeypatch.setattr(runtime, "versions", lambda _: ("24.24.0", runtime.DSH_VERSION))
    original = Path.open

    def guard(path, *args, **kwargs):
        if path.name == ".credentials.yaml":
            raise AssertionError("private files must never be opened by probes")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    assert model.agent_kwargs()["dsh_home"] == config.DSH_HOME
    state = model.probe()
    assert state["ready"] and not state["diagnosis_ready"]
    assert "install" not in state["actions"]
    assert model.perform("install", lambda _: None)["ok"]
    assert str(sandbox.parent) not in json.dumps(state)
    with pytest.raises(model.SetupError):
        model.diagnose(facts())


def test_published_install_is_immediately_selected(monkeypatch, sandbox):
    sandbox.mkdir(parents=True)
    pointer = sandbox / "runtime.txt"
    pointer.write_text("../outside", encoding="ascii")
    assert model.agent_kwargs()["dsh_bin"] == config.DSH_BIN
    pointer.write_text("runtime-012345abcdef", encoding="ascii")
    active = runtime.Runtime.under(sandbox / "runtime-012345abcdef")
    assert model.agent_kwargs()["node_bin"] == active.node
    assert model.agent_kwargs()["dsh_bin"] == active.dsh
    mark(sandbox / "home")
    assert model.agent_kwargs()["dsh_home"] == sandbox / "home"
    monkeypatch.setattr(runtime, "versions", lambda _: ("24.9.0", runtime.DSH_VERSION))
    state = model.probe()
    assert state["ready"] and state["diagnosis_ready"]


windows = pytest.mark.skipif(os.name != "nt", reason="Windows setup host")


@windows
def test_install_rollback_and_recovery(monkeypatch, sandbox):
    sandbox.mkdir(parents=True)
    pointer = sandbox / "runtime.txt"
    pointer.write_text("runtime-000000000000", encoding="ascii")
    old = runtime.active(sandbox)
    monkeypatch.setattr(
        runtime.shutil, "disk_usage", lambda _: SimpleNamespace(free=3 * 1024**3)
    )
    monkeypatch.setattr(runtime, "_node", lambda target, _: target.mkdir())
    monkeypatch.setattr(runtime, "versions", lambda _: ("", ""))
    monkeypatch.setattr(runtime, "verify_sdk", lambda _: True)
    run = Mock(return_value=0)
    monkeypatch.setattr(runtime, "run_script", run)
    failed = model.perform("install", lambda _: None)
    assert not failed["ok"] and runtime.active(sandbox) == old
    assert list(sandbox.iterdir()) == [pointer]
    monkeypatch.setattr(
        runtime,
        "versions",
        lambda selected: (
            ("", "")
            if selected == old or selected.node == config.NODE_BIN
            else ("24.24.0", runtime.DSH_VERSION)
        ),
    )
    monkeypatch.setattr(runtime, "verify_sdk", lambda _: False)
    assert not model.perform("install", lambda _: None)["ok"]
    assert runtime.active(sandbox) == old
    monkeypatch.setattr(runtime, "verify_sdk", lambda _: True)
    assert model.perform("install", lambda _: None)["ok"]
    assert runtime.active(sandbox) != old
    assert run.call_args.args[0] == runtime.SETUP
    assert str(config.DSH_HOME) not in str(run.call_args)
    assert "-InstallDir" in run.call_args.args[1]


@windows
def test_disk_check_stops_before_network(monkeypatch, sandbox):
    monkeypatch.setattr(
        runtime.shutil, "disk_usage", lambda _: SimpleNamespace(free=10)
    )
    state = model.probe()
    assert state["install_blocked"] and state["install_location"] == "none"
    assert "install" not in state["actions"]
    result = model.perform("install", lambda _: None)
    assert not result["ok"] and "2 GiB" in result["message"]
    assert not sandbox.exists() and not config.ARTIFACTS_DIR.exists()
    httpx.stream.assert_not_called()


@windows
def test_portable_fallback_only_after_consent_and_private_home(monkeypatch, sandbox):
    portable = config.ARTIFACTS_DIR / "model-runtime"
    monkeypatch.setattr(
        runtime, "available", lambda p: 30 * 1024**3 if p == portable else 500 * 1024**2
    )
    state = model.probe()
    assert state["install_location"] == "portable" and not state["install_blocked"]
    assert "应用所在磁盘" in state["install_note"] and "密钥" in state["install_note"]
    assert str(sandbox.parent.parent) not in json.dumps(state, ensure_ascii=False)
    assert not portable.exists() and not sandbox.exists()

    def fake_install(root, _progress):
        assert root == portable
        root.mkdir(parents=True)
        (root / "runtime.txt").write_text("runtime-000000000001", encoding="ascii")

    monkeypatch.setattr(runtime, "install", fake_install)
    monkeypatch.setattr(
        runtime,
        "versions",
        lambda selected: (
            ("24.24.0", runtime.DSH_VERSION)
            if selected.node.is_relative_to(portable)
            else ("", "")
        ),
    )
    result = model.perform("install", lambda _: None)
    assert result["ok"] and result["install_location"] == "existing"
    assert model.agent_kwargs()["dsh_home"] == sandbox / "home"
    assert model.agent_kwargs()["dsh_bin"].is_relative_to(portable)
    assert not sandbox.exists()
    assert not list(portable.rglob(".credentials.yaml"))
    monkeypatch.setattr(runtime, "available", lambda _: runtime.MIN_FREE + 1)
    assert model.agent_kwargs()["dsh_bin"].is_relative_to(portable)
    assert "install" not in model.probe()["actions"]


@windows
def test_prefer_private_install_on_fresh_machine(monkeypatch, sandbox):
    monkeypatch.setattr(runtime, "available", lambda p: runtime.MIN_FREE)
    state = model.probe()
    assert state["install_location"] == "private" and not state["install_blocked"]
    assert "install" in state["actions"]
    assert not sandbox.exists() and not config.ARTIFACTS_DIR.exists()


def test_use_more_spacious_application_disk_when_both_qualify(monkeypatch):
    from pathlib import PureWindowsPath

    system = PureWindowsPath("C:/user/model")
    app = PureWindowsPath("D:/app/model")
    monkeypatch.setattr(model, "_root", lambda: system)
    monkeypatch.setattr(model, "_portable", lambda: app)
    monkeypatch.setattr(runtime, "available", lambda p: (5 if p == system else 28) * 1024**3)
    location, info = model._storage(False, True)
    assert location == "portable" and "D:" in info


def test_existing_compatible_runtime_survives_stale_pointers(monkeypatch, sandbox):
    portable = config.ARTIFACTS_DIR / "model-runtime"
    for root in (sandbox, portable):
        root.mkdir(parents=True)
        (root / "runtime.txt").write_text("runtime-000000000001", encoding="ascii")
    monkeypatch.setattr(
        runtime,
        "versions",
        lambda selected: (
            ("24.24.0", runtime.DSH_VERSION)
            if selected.node == config.NODE_BIN
            else ("22.0.0", "")
        ),
    )
    monkeypatch.setattr(runtime, "available", Mock(side_effect=AssertionError))
    monkeypatch.setattr(runtime, "install", Mock(side_effect=AssertionError))
    assert model.perform("install", lambda _: None)["ok"]
    assert model.agent_kwargs()["dsh_bin"] == config.DSH_BIN
    assert (sandbox / "runtime.txt").is_file() and (portable / "runtime.txt").is_file()


def test_offline_probe_does_not_create_files(monkeypatch, tmp_path):
    selected = runtime.Runtime(tmp_path / "node.exe", tmp_path / "dsh.cmd")
    selected.node.touch()
    selected.dsh.touch()
    original = set(tmp_path.iterdir())
    monkeypatch.setattr(runtime, "_version", lambda *_: "24.24.0")
    monkeypatch.setattr(
        runtime.tempfile, "TemporaryDirectory", Mock(side_effect=AssertionError)
    )
    assert runtime.versions(selected) == ("24.24.0", "24.24.0")
    assert set(tmp_path.iterdir()) == original


@windows
def test_cancelled_dialog_receives_only_dedicated_folder(monkeypatch, sandbox):
    dialog = Mock(return_value=2)
    monkeypatch.setattr(runtime, "run_script", dialog)
    result = model.perform("configure", lambda _: None)
    assert not result["ok"] and "取消" in result["message"]
    assert dialog.call_args.args[0] == model._DIALOG
    assert dialog.call_args.args[1] == [str(sandbox / "home")]
    assert not (sandbox / "home").exists()


@windows
def test_powershell_private_writer_and_masked_window_parse(tmp_path, sandbox):
    """Run only the storage helper. No dialog, no external account, no web."""
    writer = model._DIALOG.with_name("store.ps1")
    helper = tmp_path / "exercise.ps1"
    helper.write_text(
        r"""
param([string]$writer,[string]$dialog,[string]$private)
$ErrorActionPreference = 'Stop'
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($dialog, [ref]$null, [ref]$errors)
if ($errors) { exit 3 }
. $writer
$fixture = 'sk-' + ('_' * 20)
Save-StudioCredential -Directory $private -Value $fixture
Save-StudioCredential -Directory $private -Value ($fixture + '_') -Replace
$acl = [IO.File]::GetAccessControl((Join-Path $private '.credentials.yaml'))
$rules = $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
if ($rules.Count -ne 1 -or $rules[0].IdentityReference -ne $me) { exit 4 }
""",
        encoding="ascii",
    )
    home = sandbox / "home"
    result = runtime.run_script(
        helper, [str(writer), str(model._DIALOG), str(home)], tmp_path, tmp_path, 30
    )
    assert result == 0
    assert diagnosis.is_private(home)
    assert (
        diagnosis._PROFILE.fullmatch((home / ".credentials.yaml").read_bytes())
        is not None
    )
    assert "UseSystemPasswordChar = $true" in model._DIALOG.read_text(
        encoding="utf-8-sig"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"path": "foreign"},
        {"model_ready": 1},
        {"issue": "freeform"},
        {"last_action": "unknown"},
        {"available_actions": ["diagnose"]},
    ],
)
def test_diagnostics_reject_non_allowlisted_facts_before_any_request(bad):
    with pytest.raises(model.SetupError, match="未发送"):
        model.diagnose({**facts(), **bad})
    httpx.stream.assert_not_called()


def test_diagnosis_rejects_unknown_stores_and_providers(sandbox, monkeypatch):
    home = sandbox / "home"
    mark(home)
    with pytest.raises(model.SetupError):
        model.diagnose(facts())
    monkeypatch.setattr(config, "DSH_PROVIDER", "custom")
    assert not model.probe()["diagnosis_ready"]
    with pytest.raises(model.SetupError):
        model.diagnose(facts())
    httpx.stream.assert_not_called()


def test_diagnosis_uses_only_fixed_endpoint_and_safe_fields(monkeypatch, sandbox):
    mark(sandbox / "home")
    monkeypatch.setattr(
        diagnosis,
        "_PROFILE",
        Mock(fullmatch=lambda _: Mock(group=lambda _: b"synthetic")),
    )
    advice = {"cause": "引擎未启动", "why": "尝试启动", "next": "start_docker"}

    def send(method, url, *, headers, json, trust_env, follow_redirects, timeout):
        assert method == "POST" and url == "https://api.deepseek.com/chat/completions"
        assert not follow_redirects and not trust_env and timeout.read == 20
        assert json["tool_choice"] == "none" and "tools" not in json
        assert json["max_tokens"] <= 320
        assert "synthetic" not in str(json)
        assert json["messages"][1]["content"] == encode(facts(), sort_keys=True)
        response = httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": encode(advice)}}
                ]
            },
        )
        from contextlib import nullcontext

        return nullcontext(response)

    encode = json.dumps
    monkeypatch.setattr(httpx, "stream", send)
    assert json.loads(model.diagnose(facts())) == advice
    advice["next"] = "install"
    with pytest.raises(model.SetupError):
        model.diagnose(facts())
    advice.update(next="none", cause="synthetic")
    with pytest.raises(model.SetupError):
        model.diagnose(facts())
    monkeypatch.setattr(
        httpx, "stream", Mock(side_effect=RuntimeError("external content"))
    )
    with pytest.raises(model.SetupError) as caught:
        model.diagnose(facts())
    assert (
        "external content" not in str(caught.value) and caught.value.__context__ is None
    )


def test_checksum_mismatch_never_extracts(tmp_path, monkeypatch):
    from contextlib import nullcontext

    monkeypatch.setattr(runtime, "architecture", lambda: "x64")
    request = httpx.Request("GET", "https://nodejs.org/")
    mock = httpx.Response(200, request=request, content=b"wrong checksum")
    monkeypatch.setattr(httpx, "stream", lambda *args, **kwargs: nullcontext(mock))
    monkeypatch.setattr(
        zipfile, "ZipFile", Mock(side_effect=AssertionError("no extraction"))
    )
    with pytest.raises(model.SetupError, match="校验失败"):
        runtime._node(tmp_path / "node", tmp_path)
