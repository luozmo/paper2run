"""The Studio must never adopt accounts from other applications or the team CLI."""

import json
from unittest.mock import Mock

import pytest

from app import config
from app.studio.provision import model
from app.studio.provision.manager import Setup
from app.studio.provision.model_support import compat, diagnosis, service


@pytest.fixture(autouse=True)
def sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(model, "_root", lambda: tmp_path / "profile")
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "_verified", "")
    monkeypatch.setattr(config, "DSH_HOME", tmp_path / "cli")
    monkeypatch.setattr(
        compat, "request", Mock(side_effect=AssertionError("unexpected request"))
    )
    return tmp_path


def facts():
    return {
        "model_ready": True,
        "docker_cli": True,
        "engine_ready": False,
        "restart_required": False,
        "issue": "network",
        "last_action": "check_docker",
        "available_actions": ["check_docker"],
    }


def test_no_account_is_implicitly_used(sandbox, monkeypatch):
    config.DSH_HOME.mkdir()
    marker = config.DSH_HOME / ".credentials.yaml"
    marker.write_bytes(b"fixture-marker")
    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-value")
    assert not model.probe()["ready"]
    assert not (sandbox / "profile").exists()
    with pytest.raises(model.SetupError):
        model.agent_kwargs()
    with pytest.raises(model.SetupError):
        model.diagnose(facts())
    item = service.save({"provider": "deepseek", "key": "isolated-fixture-value"})
    assert model.probe()["ready"]
    service.forget(item.revision)
    assert not model.probe()["ready"]
    assert marker.read_bytes() == b"fixture-marker"
    with pytest.raises(model.SetupError):
        model.agent_kwargs()


@pytest.mark.parametrize("action", ["install", "configure", "verify"])
def test_no_install_or_old_account_route(sandbox, action):
    from app.studio.jobs import Conflict

    engine = Mock()
    engine.probe.return_value = {
        "cli": False,
        "ready": False,
        "restart_required": False,
    }
    settings = Setup(sandbox, engine=engine)
    assert action not in settings.view()["actions"]
    with pytest.raises(Conflict):
        settings.prepare(action)
    engine.perform.assert_not_called()


@pytest.mark.parametrize("provider", ["openai", "deepseek", "custom"])
def test_diagnosis_uses_selected_route_only(provider, monkeypatch):
    item = service.save(
        {
            "provider": provider,
            "key": "fake-private-secret",
            "model": "test-model",
            "address": "https://example.invalid/v1" if provider == "custom" else "",
        }
    )
    reply = json.dumps({"cause": "test", "why": "test", "next": "check_docker"})
    sender = Mock(return_value=reply)
    monkeypatch.setattr(compat, "request", sender)
    assert model.diagnose(facts()) == reply
    sender.assert_called_once_with(item, diagnosis.prompt(facts()))
    assert "fake-private-secret" not in sender.call_args.args[1]
    assert "fake-private-secret" not in repr(item)


@pytest.mark.parametrize(
    "change",
    [
        {"token": "sensitive-value"},
        {"last_action": "configure"},
        {"issue": "raw arbitrary text"},
        {"model_ready": "true"},
        {"engine_ready": None},
        {"available_actions": ["command"]},
        {"available_actions": ["verify"]},
        {"available_actions": [{}]},
        {"issue": {}},
    ],
)
def test_diagnostics_reject_non_allowlisted_facts_before_any_request(change):
    service.save({"provider": "openai", "key": "fake-private-secret"})
    with pytest.raises(ValueError):
        model.diagnose({**facts(), **change})
    compat.request.assert_not_called()


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        "{}",
        "[]",
        '{"cause":"test","why":"test","next":"run_command"}',
        '{"cause":"test","why":"test","next":"check_docker","secret":"extra"}',
        '{"cause":"test","why":"","next":"none"}',
        "a" * 2000,
    ],
)
def test_diagnostic_text_is_never_an_action(raw, monkeypatch):
    service.save({"provider": "deepseek", "key": "fake-private-secret"})
    monkeypatch.setattr(compat, "request", Mock(return_value=raw))
    with pytest.raises(ValueError):
        model.diagnose(facts())


@pytest.mark.parametrize("provider", ["deepseek", "openai"])
def test_do_not_ignore_address_for_official_preset(provider):
    with pytest.raises(ValueError, match="自定义地址"):
        service.save(
            {
                "provider": provider,
                "key": "fake-private-secret",
                "address": "https://example.invalid/v1",
            }
        )
    assert service.current() is None
