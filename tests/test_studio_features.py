"""Windows inventory tests. All native, process and registry inputs are simulated."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.studio.provision.windows import detect


@pytest.fixture(autouse=True)
def no_launch(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Inventory cannot execute an unsimulated command")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(detect, "_management_running", lambda: True)
    monkeypatch.setitem(sys.modules, "_wmi", None)


@pytest.fixture
def windows(monkeypatch, tmp_path):
    kernel = Mock()
    kernel.GetNativeSystemInfo.side_effect = lambda buf: setattr(
        ctypes.c_ushort.from_buffer(buf), "value", 9
    )
    kernel.IsProcessorFeaturePresent.return_value = True
    monkeypatch.setattr(
        ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False
    )
    monkeypatch.setattr(
        sys,
        "getwindowsversion",
        lambda: SimpleNamespace(build=19045, product_type=1),
        raising=False,
    )
    monkeypatch.setattr(detect, "system_dir", lambda: tmp_path)
    monkeypatch.setattr(detect, "_store_wsl", lambda: "3.0.5.0")
    monkeypatch.setattr(Path, "is_file", lambda path: path.name == "wsl.exe")
    registry = {"MSI": "3.0.5.0", "LanmanServer": 2, "vmcompute": 3}
    monkeypatch.setattr(
        detect, "_reg", lambda key, name="": registry.get(key.rsplit("\\", 1)[-1])
    )
    return registry


def test_feature_disabled_even_with_vmcompute_registered(windows, monkeypatch):
    ctypes.windll.kernel32.IsProcessorFeaturePresent.return_value = False
    query = Mock(
        side_effect=["InstallState=2", "InstallState=2", "HypervisorPresent=0"]
    )
    monkeypatch.setitem(sys.modules, "_wmi", SimpleNamespace(exec_query=query))
    data = detect._windows()
    assert "VirtualMachinePlatform" in query.call_args_list[0].args[0]
    assert "Microsoft-Windows-Subsystem-Linux" in query.call_args_list[1].args[0]
    assert data["platform"] is data["wsl1"] is data["hypervisor"] is False
    assert data["wsl"] == "3.0.5.0" and data["launcher"]
    assert data["build"] == 19045 and not data["blocker"]


def test_wsl2_does_not_require_wsl1_or_vmcompute_registration(windows, monkeypatch):
    windows.pop("vmcompute")
    monkeypatch.setattr(detect, "_cim_features", lambda: ("1", "2", "-1"))
    data = detect._windows()
    assert data["platform"] and data["hypervisor"] and not data["wsl1"]
    assert not data["blocker"]


@pytest.mark.parametrize("state", ["", "3", "4", "5", "1\0\0InstallState=2"])
def test_unavailable_or_ambiguous_feature_blocks_changes(windows, monkeypatch, state):
    monkeypatch.setattr(detect, "_cim_features", lambda: (state, "1", "True"))
    data = detect._windows()
    assert data["platform"] is None and data["wsl1"] and data["hypervisor"]
    assert "启用或关闭 Windows 功能" in data["blocker"]


def test_partial_cim_failure_keeps_independent_results(windows, monkeypatch):
    query = Mock(side_effect=["InstallState=2", OSError("sensitive"), ""])
    monkeypatch.setitem(sys.modules, "_wmi", SimpleNamespace(exec_query=query))
    data = detect._windows()
    assert data["platform"] is False and not data["blocker"]
    assert data["wsl1"] is data["hypervisor"] is None


def test_platform_enabled_with_inactive_hypervisor(windows, monkeypatch):
    monkeypatch.setattr(detect, "_cim_features", lambda: ("1", "1", "False"))
    data = detect._windows()
    assert data["platform"] and data["hypervisor"] is False
    assert "手动重启" in data["blocker"]


def test_stopped_management_service_is_not_activated(monkeypatch):
    monkeypatch.setattr(detect, "_management_running", lambda: False)
    query = Mock()
    monkeypatch.setattr(detect, "_cim_features", query)
    assert detect._features() == (None, None, None)
    query.assert_not_called()


def test_powershell_fallback_is_local_and_bounded(monkeypatch, tmp_path):
    monkeypatch.setattr(detect, "system_dir", lambda: tmp_path)
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"2,1,True"))
    monkeypatch.setattr(subprocess, "run", run)
    assert detect._features() == (False, True, True)
    argv = run.call_args.args[0]
    options = run.call_args.kwargs
    shell = tmp_path / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    assert argv[0] == str(shell) and "-NoProfile" in argv and "-NonInteractive" in argv
    assert options["env"]["PSModulePath"] == str(shell.parent / "Modules")
    assert not options["shell"] and options["check"] and options["timeout"] <= 10
    assert options["cwd"] == tmp_path and options["stdin"] == subprocess.DEVNULL
    script = argv[-1]
    assert script.count(r"CimCmdlets\Get-CimInstance") == 3
    assert not any(
        word in script
        for word in ("Start-", "-ComputerName", "RunAs", "wsl.exe", "docker.exe")
    )


@pytest.mark.parametrize(
    "error", [OSError("sensitive"), subprocess.TimeoutExpired("sensitive", 8)]
)
def test_powershell_failure_is_not_a_disabled_feature(windows, monkeypatch, error):
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=error))
    data = detect._windows()
    assert data["platform"] is None
    assert "虚拟机平台" in data["blocker"] and "sensitive" not in data["blocker"]


@pytest.mark.parametrize("msi", ["3.0.5", "3.0.5.0", None])
def test_agreeing_wsl_records(windows, monkeypatch, msi):
    windows["MSI"] = msi
    monkeypatch.setattr(detect, "_cim_features", lambda: ("1", "2", "1"))
    data = detect._windows()
    assert data["wsl"] == "3.0.5.0" and not data["blocker"]


@pytest.mark.parametrize("msi", ["2.1.4.0", "sensitive", 5])
def test_conflicting_or_malformed_wsl_records(windows, monkeypatch, msi):
    windows["MSI"] = msi
    monkeypatch.setattr(detect, "_cim_features", lambda: ("1", "2", "True"))
    data = detect._windows()
    assert data["wsl"] == "unknown"
    assert "WSL" in data["blocker"] and "sensitive" not in data["blocker"]


@pytest.mark.parametrize("per_user", [True, False])
@pytest.mark.parametrize("value", ["InstallLocation", "DisplayIcon"])
def test_custom_desktop_registry_locations(monkeypatch, tmp_path, per_user, value):
    root = tmp_path / "自定义目录" / "Docker Desktop"
    desktop = root / "Docker Desktop.exe"
    cli = root / "resources" / "bin" / ("docker.exe" if os.name == "nt" else "docker")

    def reg(key, name="", *, user=False):
        if user == per_user:
            if not name:
                return True
            if name == value:
                return f'"{root}"' if name == "InstallLocation" else f'"{desktop}",0'
        return None

    monkeypatch.setattr(detect, "_reg", reg)
    monkeypatch.setattr(Path, "is_file", lambda path: path in (desktop, cli))
    monkeypatch.setattr(os, "get_exec_path", list)
    monkeypatch.delenv("PAPER2RUN_DOCKER_BIN", raising=False)
    monkeypatch.setattr(os, "access", lambda path, mode: path == cli)
    assert detect._desktop() == (desktop, True)
    assert detect._cli(desktop) == cli


def test_existing_cli_discovers_its_own_installation(monkeypatch, tmp_path):
    desktop = tmp_path / "Docker Desktop.exe"
    cli = tmp_path / "Resources" / "BIN" / "docker.exe"
    monkeypatch.setattr(Path, "is_file", lambda path: path == desktop)
    assert detect._adjacent_desktop(cli) == desktop
    assert detect._adjacent_desktop(tmp_path / "other" / "docker.exe") is None
