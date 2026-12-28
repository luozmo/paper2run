"""All process, signature and download boundaries are simulated during these tests."""

from __future__ import annotations

import json
import subprocess
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from app.studio.provision import windows
from app.studio.provision.windows import actions, detect
from app.studio.provision.windows.detect import Inventory

CLI = Path("private-directory/docker.exe")
DESKTOP = Path("private-directory/Docker Desktop.exe")
WSL = Path("System32/wsl.exe")
BASE = Inventory(True, arch="amd64", wsl="3.0.5.0", platform=True, launcher=WSL)
LOCAL = replace(BASE, cli=CLI, desktop=DESKTOP, context=("private-selector",))
EXTERNAL = replace(LOCAL, external=True, blocker="local conditions do not apply")
_VERIFY_SIGNATURE = actions._verified
_RUN_POWERSHELL = actions._powershell
_CHECK_SPACE = actions.require_space


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("No real processes or network permitted")

    monkeypatch.setattr(windows, "_last", None)
    monkeypatch.setattr(windows, "_restart_required", False)
    monkeypatch.setattr(windows, "inventory", lambda: BASE)
    monkeypatch.setattr(actions, "_verified", forbidden)
    monkeypatch.setattr(actions, "require_space", Mock())
    monkeypatch.setattr(actions, "_powershell", forbidden)
    monkeypatch.setattr(httpx, "stream", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)


def _simulate(monkeypatch, item):
    monkeypatch.setattr(windows, "inventory", lambda: item)


@pytest.mark.parametrize("status", ["ready", "windows", "unavailable"])
def test_running_experiment_starts_only_stopped_desktop(monkeypatch, status):
    _simulate(monkeypatch, LOCAL)
    monkeypatch.setattr(actions, "local_endpoint", lambda item: True)
    start = Mock()
    monkeypatch.setattr(actions, "start", start)
    monkeypatch.setattr(windows.time, "sleep", lambda _: None)
    check = Mock(side_effect=[status, "unavailable", "ready"])
    monkeypatch.setattr(actions, "check", check)
    issue = windows.ensure_local(print, check_cancel=lambda: None)
    assert bool(issue) == (status == "windows")
    assert start.call_count == (1 if status == "unavailable" else 0)
    assert check.call_count == (3 if status == "unavailable" else 1)
    assert windows.probe()["ready"] is (not issue)


def test_run_stops_waiting_on_cancel_or_timeout(monkeypatch):
    from app.approval import HumanReviewCancelled
    from types import SimpleNamespace

    _simulate(monkeypatch, LOCAL)
    monkeypatch.setattr(actions, "local_endpoint", lambda item: True)
    monkeypatch.setattr(actions, "start", Mock())
    monkeypatch.setattr(actions, "check", Mock(return_value="unavailable"))
    clock = SimpleNamespace(now=0)
    clock.monotonic = lambda: clock.now
    clock.sleep = lambda seconds: setattr(clock, "now", clock.now + seconds)
    monkeypatch.setattr(windows, "time", clock)

    def cancel():
        if clock.now:
            raise HumanReviewCancelled()

    with pytest.raises(HumanReviewCancelled):
        windows.ensure_local(print, check_cancel=cancel)
    assert clock.now == 1
    assert "2 分钟" in windows.ensure_local(print, check_cancel=lambda: None)
    assert clock.now == 121
    assert actions.start.call_count == 2


def test_no_activation_for_probe_or_changed_endpoint(monkeypatch):
    _simulate(monkeypatch, LOCAL)
    monkeypatch.setattr(actions, "local_endpoint", Mock(side_effect=[True, True, False]))
    monkeypatch.setattr(actions, "start", Mock())
    monkeypatch.setattr(actions, "check", Mock(return_value="unavailable"))
    monkeypatch.setattr(windows.time, "sleep", lambda _: None)
    assert not windows.check_local(print)
    actions.start.assert_not_called()
    assert "连接发生变化" in windows.ensure_local(print, check_cancel=lambda: None)
    assert actions.check.call_count == 2
    assert actions.start.call_count == 1


def test_inventory_never_launches_anything(monkeypatch):
    # Real read-only detection with every process and download forbidden.
    monkeypatch.setattr(windows, "inventory", detect.inventory)
    data = windows.probe()
    assert not data["ready"] and data["engine"] == "unknown"
    assert data["status"] != "unknown"


@pytest.mark.parametrize(
    "item, expected",
    [
        (Inventory(False), "unsupported"),
        (replace(BASE, wsl="", platform=False), "need_wsl"),
        (replace(BASE, platform=False), "need_wsl"),
        (replace(BASE, wsl="2.1.4.0"), "old_wsl"),
        (replace(BASE, wsl="2.1.5.0"), "need_docker"),
        (replace(BASE, wsl="2.10.0.0"), "need_docker"),
        (replace(BASE, wsl="unknown"), "old_wsl"),
        (replace(BASE, wsl="", launcher=None), "missing_tool"),
        (replace(BASE, registered=True), "incomplete"),
        (replace(BASE, invalid_cli=True), "bad_path"),
        (replace(BASE, restart=True), "restart"),
        (replace(BASE, blocker="needs firmware"), "blocked"),
        (replace(BASE, external=True), "need_cli"),
        (replace(BASE, cli=CLI), "check"),
        (replace(LOCAL, wsl=""), "check"),
        (replace(EXTERNAL, wsl="", restart=True), "check"),
        (replace(EXTERNAL, windows=False), "check"),
    ],
)
def test_probe_uses_evidence_and_redacts(monkeypatch, item, expected):
    _simulate(monkeypatch, item)
    state = windows.probe()
    assert state["status"] == expected
    assert not state["ready"] and "private" not in json.dumps(state)
    assert bool(state["action"]) == bool(state["label"]) == bool(state["detail"])


@pytest.mark.parametrize(
    "action", ["", "wsl --install", "start_docker; echo", None, {}, []]
)
def test_arbitrary_input_rejected(action):
    assert windows.perform(action, print)["status"] == "invalid"


def test_confirmed_step_is_rechecked_and_serialized(monkeypatch):
    assert windows.probe()["action"] == "install_docker"
    _simulate(monkeypatch, LOCAL)
    assert windows.perform("install_docker", print)["status"] == "changed"
    with windows._LOCK:
        assert windows.perform("check_docker", print)["status"] == "busy"


@pytest.mark.parametrize(
    "result, expected",
    [
        (0, "unverified"),
        (3010, "restart"),
        (1223, "cancelled"),
        (1602, "cancelled"),
        (1460, "authorization_incomplete"),
        (60001, "authorization_incomplete"),
        (8, "failed"),
    ],
)
def test_install_exit_alone_does_not_mean_ready(monkeypatch, result, expected):
    monkeypatch.setattr(actions, "install", lambda *_: result)
    state = windows.perform("install_docker", print)
    assert state["status"] == expected
    assert state["restart_required"] == (expected == "restart")
    assert not state["ready"]
    if result == 3010:
        assert not windows.probe()["action"]


def test_install_rechecks_and_never_starts_desktop(monkeypatch):
    def installed(*args):
        _simulate(monkeypatch, LOCAL)
        return 0

    monkeypatch.setattr(actions, "install", installed)
    result = windows.perform("install_docker", print)
    assert result["ok"] and not result["ready"]
    assert windows.probe()["action"] == "start_docker"
    assert windows.probe()["engine"] == "unknown"


def test_engine_failure_offers_start_then_demands_verification(monkeypatch):
    _simulate(monkeypatch, LOCAL)
    monkeypatch.setattr(actions, "check", lambda *_: "unavailable")
    assert not windows.perform("check_docker", print)["ok"]
    assert windows.probe()["action"] == "start_docker"
    launch = Mock()
    monkeypatch.setattr(actions, "_verified", lambda *_: nullcontext())
    monkeypatch.setattr(subprocess, "Popen", launch)
    started = windows.perform("start_docker", print)
    assert launch.call_args.args[0] == [str(DESKTOP)]
    assert started["ok"] and not started["ready"]
    assert windows.probe()["action"] == "check_docker"


def test_slow_local_engine_can_be_opened_after_timeout(monkeypatch):
    _simulate(monkeypatch, LOCAL)
    monkeypatch.setattr(actions, "_verified", lambda *_: nullcontext())
    monkeypatch.setattr(
        subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("docker", 20))
    )
    assert windows.perform("check_docker", print)["status"] == "unavailable"
    assert windows.probe()["action"] == "start_docker"


@pytest.mark.parametrize(
    "reply, code, expected",
    [
        (b"linux\r\n", 0, "ready"),
        (b"linux", 1, "unavailable"),
        (b"windows", 0, "wrong_engine"),
        (b"noise", 0, "unavailable"),
    ],
)
def test_external_only_uses_existing_cli_and_linux_server(
    monkeypatch, reply, code, expected
):
    _simulate(monkeypatch, EXTERNAL)
    run = Mock(
        return_value=subprocess.CompletedProcess([], code, reply, b"private-password")
    )
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(actions, "_verified", lambda *_: nullcontext())
    result = windows.perform("check_docker", print)
    assert result["status"] == expected
    assert "private" not in json.dumps(result)
    assert run.call_args.args[0] == [str(CLI), "version", "--format", "{{.Server.Os}}"]
    assert run.call_args.kwargs["shell"] is False
    assert windows.probe()["ready"] == (expected == "ready")
    assert windows.probe()["action"] == "check_docker"
    _simulate(monkeypatch, replace(EXTERNAL, context=("different",)))
    assert not windows.probe()["ready"]


@pytest.mark.parametrize(
    "initial, action, exe, args",
    [
        (
            replace(BASE, wsl="", platform=False),
            "install_wsl",
            WSL,
            "'--install','--no-distribution'",
        ),
        (replace(BASE, wsl="2.1.4"), "update_wsl", WSL, "'--update'"),
        (
            replace(BASE, platform=False),
            "install_wsl",
            WSL.parent / "dism.exe",
            "'/NoRestart'",
        ),
    ],
)
def test_exact_windows_actions_require_admin_and_no_auto_reboot(
    monkeypatch, initial, action, exe, args
):
    _simulate(monkeypatch, initial)
    shell = Mock(return_value=subprocess.CompletedProcess([], 3010))
    verify = Mock(return_value=nullcontext())
    monkeypatch.setattr(actions, "system_dir", lambda: WSL.parent)
    monkeypatch.setattr(actions, "_powershell", shell)
    monkeypatch.setattr(actions, "_verified", verify)
    assert windows.perform(action, print)["restart_required"]
    script = shell.call_args.args[0]
    assert args in script and "-Verb RunAs" in script
    assert "Restart-Computer" not in script and "shutdown" not in script
    assert shell.call_args.kwargs["P2R_SYSTEM_TOOL"] == str(exe)
    verify.assert_called_once_with(exe, microsoft=True)


def test_unsafe_signature_blocks_installer(monkeypatch):
    def failed(*args):
        raise actions.StepError("签名不可信。")

    monkeypatch.setattr(actions, "_download", lambda *_: None)
    monkeypatch.setattr(actions, "_verified", failed)
    assert windows.perform("install_docker", print)["message"] == "签名不可信。"


def test_install_flags_scope_and_consent(monkeypatch):
    monkeypatch.setattr(actions, "_download", lambda *_: None)
    verify = Mock(return_value=nullcontext())
    popen = Mock()
    popen.return_value.wait.return_value = 0
    monkeypatch.setattr(actions, "_verified", verify)
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert actions.install(BASE, print) == 0
    argv = popen.call_args.args[0]
    assert argv[1:] == ["install", "--user", "--backend=wsl-2"]
    assert verify.call_args.args[0] == Path(argv[0])
    assert popen.call_args.kwargs["shell"] is False


def test_download_checks_origin_size_and_redirects(monkeypatch, tmp_path):
    def serve(code, size, body):
        response = httpx.Response(
            code,
            headers={"content-length": str(size)},
            stream=httpx.ByteStream(body),
            request=httpx.Request("GET", "https://desktop.docker.com/"),
        )
        stream = Mock(return_value=nullcontext(response))
        monkeypatch.setattr(httpx, "stream", stream)
        return stream

    stream = serve(200, 3, b"abc")
    path = tmp_path / "test.bin"
    actions._download("arm64", path, print)
    assert path.read_bytes() == b"abc"
    assert stream.call_args.args[1].startswith(
        "https://desktop.docker.com/win/main/arm64/"
    )
    assert stream.call_args.kwargs["follow_redirects"] is False
    for i, params in enumerate([(302, 0, b""), (200, 64, b"x"), (200, 2**40, b"")]):
        serve(*params)
        with pytest.raises(actions.StepError):
            actions._download("amd64", tmp_path / str(i), print)


def test_no_leaking_paths_on_errors(monkeypatch):
    monkeypatch.setattr(
        actions, "install", Mock(side_effect=OSError("private-profile-path"))
    )
    state = windows.perform("install_docker", print)
    assert not state["ok"] and "private" not in json.dumps(state)


@pytest.mark.parametrize(
    "signed_by, microsoft, allowed",
    [
        (b"Docker Inc", False, True),
        (b"Docker Inc.", False, True),
        (b"Unrelated Company", False, False),
        (b"Docker Inc Example", False, False),
        (b"Microsoft Windows", True, True),
        (b"Microsoft Windows", False, False),
        (b"Docker Inc", True, False),
        (b"", True, False),
    ],
)
def test_code_signer_must_match_expected_publisher(
    monkeypatch, signed_by, microsoft, allowed
):
    kernel = Mock()
    kernel.CreateFileW.return_value = 99
    monkeypatch.setattr(actions.ctypes, "windll", Mock(kernel32=kernel), raising=False)
    ps = Mock(return_value=subprocess.CompletedProcess([], 0, signed_by))
    monkeypatch.setattr(actions, "_powershell", ps)
    expected = nullcontext() if allowed else pytest.raises(actions.StepError)
    with expected, _VERIFY_SIGNATURE(CLI, microsoft=microsoft):
        assert allowed
    assert "Get-AuthenticodeSignature -LiteralPath" in ps.call_args.args[0]
    assert "private-directory" not in ps.call_args.args[0]
    kernel.CloseHandle.assert_called_once()


def test_powershell_uses_exact_path_and_no_profile(monkeypatch):
    run = Mock()
    monkeypatch.setattr(actions, "system_dir", lambda: WSL.parent)
    monkeypatch.setattr(subprocess, "run", run)
    _RUN_POWERSHELL("fixed_script", 30, P2R_SIGNED_FILE="name with spaces ' and $")
    argv = run.call_args.args[0]
    assert argv[0] == str(WSL.parent / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    assert "-NoProfile" in argv and "-NonInteractive" in argv
    assert argv[-1] == "fixed_script" and not run.call_args.kwargs["shell"]


def test_engine_cache_expires(monkeypatch):
    _simulate(monkeypatch, LOCAL)
    monkeypatch.setattr(actions, "check", lambda *_: "ready")
    monkeypatch.setattr(windows.time, "monotonic", lambda: 0)
    assert windows.perform("check_docker", print)["ready"]
    assert windows.probe()["ready"]
    monkeypatch.setattr(windows.time, "monotonic", lambda: 121)
    assert not windows.probe()["ready"]


def test_no_commands_from_configured_path(monkeypatch, tmp_path):
    fake = tmp_path / "readme.cmd"
    fake.touch()
    monkeypatch.setenv("PAPER2RUN_DOCKER_BIN", str(fake))
    assert detect._cli(None) is None
    monkeypatch.setenv("PAPER2RUN_DOCKER_BIN", "docker --version")
    assert detect._cli(None) is None


def test_custom_context_is_only_used_to_select_existing_engine(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    (tmp_path / "config.json").write_text(
        json.dumps(
            {"currentContext": "class-lab", "auths": {"unused": "private-marker"}}
        ),
        encoding="utf-8",
    )
    external, context = detect._context(None)
    assert external and "private-marker" not in repr(context)
    _simulate(monkeypatch, replace(BASE, cli=CLI, external=external, context=context))
    assert windows.probe()["action"] == "check_docker"
    assert "class-lab" not in json.dumps(windows.probe())


@pytest.mark.parametrize(
    "item, action, budget",
    [
        (BASE, "install_docker", 9),
        (replace(BASE, wsl="", platform=False), "install_wsl", 3),
        (replace(BASE, wsl="2.1.4"), "update_wsl", 3),
    ],
)
def test_low_disk_space_prevents_download_and_system_actions(
    monkeypatch, tmp_path, item, action, budget
):
    _simulate(monkeypatch, item)
    monkeypatch.setattr(actions, "require_space", _CHECK_SPACE)
    monkeypatch.setattr(actions, "system_dir", lambda: tmp_path)
    monkeypatch.setattr(actions.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    usage = Mock(return_value=Mock(free=360 * 1024**2))
    monkeypatch.setattr(actions.shutil, "disk_usage", usage)
    assert windows.probe()["action"] == action
    usage.assert_not_called()
    result = windows.perform(action, print)
    assert not result["ok"] and not result["restart_required"]
    assert "360 MB" in result["message"] and f"{budget} GB" in result["message"]
    assert str(tmp_path) not in result["message"]
    usage.assert_called_once()


def test_temp_volume_checked_separately(monkeypatch):
    class Disk:
        def __init__(self, volume):
            self.volume = volume

        def stat(self):
            return Mock(st_dev=self.volume)

    monkeypatch.setattr(actions, "_local", lambda _: True)
    monkeypatch.setattr(actions, "Path", Disk)
    monkeypatch.setattr(actions, "system_dir", lambda: Disk("system"))
    monkeypatch.setenv("LOCALAPPDATA", "system")
    monkeypatch.setattr(actions.tempfile, "gettempdir", lambda: "temp")
    monkeypatch.setattr(
        actions.shutil,
        "disk_usage",
        lambda p: Mock(free=(6 if p.volume == "system" else 2) * 1024**3),
    )
    with pytest.raises(actions.StepError, match="临时文件夹"):
        _CHECK_SPACE(docker=True)
    _CHECK_SPACE(docker=True, downloaded=True)


def test_install_checks_space_again_after_download(monkeypatch):
    download = Mock()
    monkeypatch.setattr(actions, "_download", download)
    actions.require_space.side_effect = [None, actions.StepError("下载后空间不足")]
    result = windows.perform("install_docker", print)
    assert result["message"] == "下载后空间不足"
    download.assert_called_once()
    assert actions.require_space.call_args.kwargs == {
        "docker": True,
        "downloaded": True,
    }


def test_disk_query_error_stops_setup(monkeypatch):
    monkeypatch.setattr(actions, "require_space", _CHECK_SPACE)
    monkeypatch.setattr(
        actions, "system_dir", Mock(side_effect=OSError("private-drive"))
    )
    result = windows.perform("install_docker", print)
    assert not result["ok"] and "无法确认" in result["message"]
    assert "private-drive" not in result["message"]
