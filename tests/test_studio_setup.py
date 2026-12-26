"""Contract tests. No real installer, network provider or system action is invoked."""

import json
import time

import pytest

from app.studio.jobs import Conflict
from app.studio.provision.manager import Setup


class Local:
    def __init__(self):
        self.calls = []
        self.ready = False
        self.facts = None
        self.fail = False
        self.answer = {
            "cause": "网络暂不可用",
            "why": "等待网络恢复",
            "next": "check_docker",
        }

    def probe(self):
        return {
            "ready": self.ready,
            "cli": True,
            "diagnosis_ready": True,
            "restart_required": False,
            "label": "连接检查",
            "action": "" if self.ready else "check_docker",
            "detail": "准备连接",
        }

    def perform(self, action, progress):
        self.calls.append(action)
        if self.fail:
            raise RuntimeError("测试专用异常正文")
        progress("正在测试")
        return {"ok": False, "message": "网络异常"}

    def diagnose(self, facts):
        self.facts = facts
        return json.dumps(self.answer)


def complete(manager, action):
    ticket = manager.prepare(action)["ticket"]
    manager.confirm(action, ticket)
    timeout = time.monotonic() + 4
    while time.monotonic() < timeout:
        snapshot = manager.view()
        if not snapshot["last"]["running"]:
            return snapshot
        time.sleep(0.01)
    pytest.fail("timeout")


def test_reject_stale_and_unavailable(tmp_path):
    local = Local()
    m = Setup(tmp_path, engine=local, provider=local)
    with pytest.raises(Conflict):
        m.prepare("install_docker")
    one = m.prepare("check_docker")
    with pytest.raises(Conflict):
        m.confirm("verify", one["ticket"])
    local.ready = True
    with pytest.raises(Conflict):
        m.confirm("check_docker", one["ticket"])
    assert not local.calls


def test_action_requires_fresh_approval(tmp_path):
    local = Local()
    m = Setup(tmp_path, engine=local, provider=local)
    req = m.prepare("check_docker")
    assert local.calls == []
    m.confirm(req["action"], req["ticket"])
    with pytest.raises(Conflict):
        m.confirm(req["action"], req["ticket"])


@pytest.mark.parametrize(
    "live, expect_restart", [(True, False), (False, True), (None, True)]
)
def test_reboot_feedback_uses_live_state(tmp_path, monkeypatch, live, expect_restart):
    local = Local()
    state = local.probe()
    state.update(platform=True, hypervisor=live)
    monkeypatch.setattr(local, "probe", lambda: state)
    (tmp_path / "setup.json").write_text(
        json.dumps(
            {
                "action": "install_wsl",
                "ok": True,
                "restart_required": True,
                "message": "等待重启",
                "running": False,
            }
        ),
        encoding="utf8",
    )
    m = Setup(tmp_path, engine=local, provider=local)
    last = m.view()["last"]
    assert last["restart_required"] is expect_restart
    assert ("重启生效" in last["message"]) is (not expect_restart)
    assert not local.calls


def test_diagnosis_requires_another_confirmation(tmp_path):
    local = Local()
    m = Setup(tmp_path, engine=local, provider=local)
    assert "diagnose" not in m.view()["actions"]
    failed = complete(m, "check_docker")
    assert not failed["last"]["ok"] and local.facts is None
    assert complete(m, "diagnose")["advice"] == local.answer
    assert local.facts["issue"] == "network"
    assert local.calls == ["check_docker"]
    assert set(local.facts) == {
        "issue",
        "model_ready",
        "last_action",
        "docker_cli",
        "engine_ready",
        "restart_required",
        "available_actions",
    }
    assert "网络暂不可用" not in m.file.read_text(encoding="utf-8")


def test_unavailable_model_suggestion_blocked(tmp_path):
    local = Local()
    m = Setup(tmp_path, engine=local, provider=local)
    complete(m, "check_docker")
    local.answer["next"] = "install_docker"
    out = complete(m, "diagnose")
    assert not out["last"]["ok"] and not out["advice"]
    assert local.calls == ["check_docker"]


def test_setup_restart_and_failed_exception_not_forwarded(tmp_path):
    local = Local()
    (tmp_path / "setup.json").write_text(
        '{"action":"verify","running":true}', encoding="utf-8"
    )
    m = Setup(tmp_path, engine=local, provider=local)
    assert not m.view()["last"]["running"]
    assert not local.calls
    local.fail = True
    result = complete(m, "check_docker")
    assert not result["last"]["ok"]
    assert "测试专用异常正文" not in m.file.read_text(encoding="utf-8")


def test_single_owner_does_not_interrupt_another_service(tmp_path):
    from app.studio.check_reference import wait
    from app.studio.server import Studio

    with Studio(0, root=tmp_path) as original:
        task = original.jobs.start(
            "pdf", "任务", lambda job: job.ask("论文", "选择", ["finish"])
        )
        current = wait(task, "waiting")
        with pytest.raises(RuntimeError, match="已经在运行"):
            Studio(0, root=tmp_path)
        assert task.snapshot() == current
        assert (
            json.loads((task.directory / "state.json").read_text(encoding="utf8"))
            == current
        )
        task.stop()
        wait(task, "stopped")
    with Studio(0, root=tmp_path) as next_server:
        assert next_server.jobs.list()[0]["status"] == "stopped"


def test_tampered_example_does_not_replace_cache(tmp_path, monkeypatch):
    from contextlib import contextmanager

    import httpx

    from app.studio.sources import fetch

    file = tmp_path / "version.pdf"
    file.write_bytes(b"original")

    @contextmanager
    def response(*_args, **_kwargs):
        yield httpx.Response(
            200, content=b"new", request=httpx.Request("GET", "https://example.org")
        )

    monkeypatch.setattr(httpx, "stream", response)
    with pytest.raises(ValueError, match="版本不符"):
        fetch("https://example.org", file, expected="not-matching")
    assert file.read_bytes() == b"original"
    assert not file.with_suffix(".part").exists()
