"""No installation, system changes, downloads or elevation."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from app.studio.jobs import Conflict
from app.studio.provision import windows
from app.studio.provision.manager import Setup
from app.studio.provision.windows import Inventory, actions, storage

G = storage.GIB
C = storage.Volume("C:", G // 2, 120 * G, "NTFS", "sys")
D = storage.Volume("D:", 30 * G, 340 * G, "NTFS", "data")
BOTH = [C, D]


def test_other_drive_leaves_system_shortfall_visible():
    result = storage.plan(BOTH, "C:", phase="platform")
    assert set(result["selected"].values()) == {"D:"}
    assert len(result["platform"]) == 2
    assert result["platform"][0]["shortfall"] == 3 * G // 2
    assert result["docker"][0]["needed"] == 2 * G
    assert result["docker"][1]["needed"] == 13 * G + storage.PACKAGE_BYTES
    assert "1536" in result["shortage"]
    assert "C:" in result["shortage"]


def test_shared_volume_sums_and_stages_are_independent():
    here = replace(C, free=4 * G)
    result = storage.plan([here], "C:", phase="platform")
    assert not result["shortage"]
    assert result["platform"][0]["needed"] == 3 * G
    assert result["docker"][0]["shortfall"] > 0
    assert storage.plan([here], "C:")["shortage"]
    assert storage.plan([replace(here, free=15 * G)], "C:", package=0)["shortage"] == ""


def test_split_on_three_drives():
    vols = [
        replace(C, free=3 * G),
        replace(D, free=8 * G),
        replace(D, drive="E:", uid="other", free=7 * G),
    ]
    result = storage.plan(vols, "C:")
    assert not result["shortage"]
    assert set(result["selected"].values()) == {"D:", "E:"}
    assert len(result["paths"]) == 3
    assert result["paths"]["disk"] not in result["paths"]["program"]


@pytest.mark.parametrize("value", ["Z:", r"D:\Other", None, [], False, ".."])
def test_no_browser_paths(value):
    with pytest.raises(ValueError):
        storage.plan(BOTH, "C:", {r: value for r in storage.ROLES})


def test_unavailable_volumes():
    result = storage.plan([C, replace(D, reason="只读")], "C:")
    assert set(result["selected"].values()) == {"C:"}
    with pytest.raises(ValueError):
        storage.plan([D], "C:")


def test_drive_swap_and_capacity_change(monkeypatch):
    healthy = storage.plan([replace(C, free=3 * G), D], "C:")
    for invalid in (BOTH, [replace(C, free=3 * G), replace(D, uid="changed")]):
        monkeypatch.setattr(
            storage,
            "scan",
            lambda *a, invalid=invalid, **kw: storage.plan(invalid, "C:"),
        )
        with pytest.raises(ValueError):
            storage.recheck(healthy)


def test_approval_invalidated_by_drive_change(tmp_path, monkeypatch):
    volumes = [replace(C, free=20 * G), D]
    provider = Mock()
    provider.probe.return_value = {"ready": False, "actions": []}
    monkeypatch.setattr(
        windows,
        "probe",
        lambda: {
            "supported": True,
            "build": 19045,
            "ready": False,
            "action": "install_docker",
            "cli": False,
            "label": "本地安装",
            "detail": "资料",
            "restart_required": False,
        },
    )
    monkeypatch.setattr(
        storage,
        "scan",
        lambda selection=None, **kw: storage.plan(volumes, "C:", selection, **kw),
    )
    run = Mock()
    monkeypatch.setattr(windows, "perform", run)
    setup = Setup(tmp_path, provider=provider)
    ticket = setup.prepare("install_docker")
    setup.preferences({"program": "C:", "disk": "D:", "scratch": "D:"})
    with pytest.raises(Conflict):
        setup.confirm(ticket["action"], ticket["ticket"])
    ticket = setup.prepare("install_docker")
    volumes[0] = C
    with pytest.raises(Conflict):
        setup.confirm(ticket["action"], ticket["ticket"])
    run.assert_not_called()
    assert Setup(tmp_path, provider=provider).choice["disk"] == "D:"


def test_install_command_and_user_confirmation(monkeypatch, tmp_path):
    item = Inventory(True, arch="amd64")
    plan = storage.plan([replace(C, free=4 * G), D], "C:")
    plan["paths"]["scratch"] = str(tmp_path)
    shell = Mock(return_value=Mock(returncode=0))
    fake = tmp_path / "fake.exe"
    from contextlib import nullcontext

    monkeypatch.setattr(storage, "recheck", lambda *a, **kw: plan)
    monkeypatch.setattr(actions, "_verified", lambda *a: nullcontext())
    monkeypatch.setattr(actions, "_matches", lambda p: True)
    monkeypatch.setattr(actions, "_source", lambda *a: fake)
    monkeypatch.setattr(actions, "_powershell", shell)
    assert actions.install_planned(item, lambda _: None, plan) == 0
    args = shell.call_args
    assert (
        "--installation-dir=" in args.args[0]
        and "--wsl-default-data-root=" in args.args[0]
    )
    assert "--user" not in args.args[0] and "--accept-license" not in args.args[0]
    assert args.kwargs["P2R_APP"] != args.kwargs["P2R_DISK"]
    assert args.kwargs["TEMP"] == args.kwargs["TMP"] == str(tmp_path)


def test_existing_mismatch_never_executed(monkeypatch, tmp_path):
    file = tmp_path / storage.PINNED_BUILD / "Docker Desktop Installer.exe"
    file.parent.mkdir()
    file.write_bytes(b"incomplete")
    with pytest.raises(actions.StepError, match="校验"):
        actions._source(Inventory(True, arch="amd64"), tmp_path, lambda _: None)
    assert file.read_bytes() == b"incomplete"


def _mock_setup(tmp_path, monkeypatch):
    provider = Mock()
    provider.probe.return_value = {"ready": True, "diagnosis_ready": True}
    monkeypatch.setattr(
        windows,
        "probe",
        lambda: {
            "supported": True,
            "build": 19045,
            "ready": False,
            "action": "install_wsl",
            "arch": "amd64",
            "cli": False,
            "label": "本地安装",
            "detail": "资料",
            "restart_required": False,
        },
    )
    monkeypatch.setattr(
        storage,
        "scan",
        lambda selection=None, *, phase, cached=False: storage.plan(
            [replace(C, free=5 * G), D],
            "C:",
            selection,
            phase=phase,
            package=0 if cached else storage.PACKAGE_BYTES,
        ),
    )
    monkeypatch.setattr(
        actions,
        "cache_file",
        lambda layout: (
            tmp_path / ("alt.exe" if layout.get("alternate") else "first.exe")
        ),
    )
    return Setup(tmp_path, provider=provider)


def test_stale_tab_rejected_and_import_remembers_drive(tmp_path, monkeypatch):
    m = _mock_setup(tmp_path, monkeypatch)
    receiver = Mock()
    monkeypatch.setattr(actions, "import_package", receiver)
    stale = m.view()["system"]["storage"]["target_id"]
    new = m.preferences({"scratch": "C:", "program": "D:", "disk": "D:"})["system"][
        "storage"
    ]["target_id"]
    with pytest.raises(Conflict):
        m.add_package(None, 42, stale)
    receiver.assert_not_called()
    m.add_package(None, 42, new)
    receiver.assert_called_once()
    assert Setup(tmp_path).choice["scratch"] == "C:"


def test_corrupt_package_does_not_block_platform(tmp_path, monkeypatch):
    m = _mock_setup(tmp_path, monkeypatch)
    (tmp_path / "first.exe").write_bytes(b"broken")
    system = m.view()["system"]
    assert system["storage"]["alternate"] and "space_warning" not in system
    assert m.prepare("install_wsl")["ticket"]
    (tmp_path / "alt.exe").write_bytes(b"broken2")
    assert m.view(refresh=True)["system"]["storage"]["cache_blocked"]
    assert m.prepare("install_wsl")["ticket"]


def test_signature_timeout_does_not_block_other_capabilities(tmp_path, monkeypatch):
    import subprocess

    m = _mock_setup(tmp_path, monkeypatch)
    (tmp_path / "first.exe").write_bytes(b"fake test bytes")
    monkeypatch.setattr(actions, "_matches", lambda _: True)
    monkeypatch.setattr(
        actions, "_verified", Mock(side_effect=subprocess.TimeoutExpired("ignored", 90))
    )
    state = m.view()
    assert "cache_issue" in state["system"]["storage"]
    assert state["model"]["ready"]
    assert "install_wsl" in state["actions"]
    assert not state["last"]
