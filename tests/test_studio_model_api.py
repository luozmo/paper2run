"""Isolated Studio service contracts. No real credentials, projects or remote calls."""

import json
import os
import threading
from pathlib import Path

import httpx
import pytest

from app.studio.jobs import Conflict
from app.studio.provision import model
from app.studio.provision.model_support import compat, service
from app.studio.server import Studio

FAKE = "test-only-not-an-actual-credential"
API = "/api/setup/model/"


@pytest.fixture(autouse=True)
def isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(model, "_root", lambda: tmp_path / "model")
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "_verified", "")


def custom(**extra):
    return {
        "provider": "custom",
        "address": "https://api.example.org/v1",
        "model": "custom-1",
        "key": FAKE,
        **extra,
    }


@pytest.mark.parametrize(
    ("value", "kind", "base"),
    [
        ("https://example.org", "responses", "https://example.org/v1"),
        ("https://example.org/api/v1/", "chat", "https://example.org/api/v1"),
        (
            "https://EXAMPLE.org:443/api/v1/responses",
            "responses",
            "https://example.org/api/v1",
        ),
        ("https://example.org/v1/chat/completions/", "chat", "https://example.org/v1"),
        ("http://127.0.0.1:8877/v1", "chat", "http://127.0.0.1:8877/v1"),
        ("http://[::1]:8080/v1", "responses", "http://[::1]:8080/v1"),
    ],
)
def test_endpoints(value, kind, base):
    assert service.endpoint(value, kind) == base


@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.org",
        "ftp://example.org",
        "http://example.org/v1",
        "https://u@example.org",
        "https://example.org/v1?token=test",
        "https://example.org/v1#code",
        "https://example.org/../v1",
        "https://example.org:999999",
        "https://example.org/v1/chat/completions",
        "https://example.org/v1\\error",
        "https://example.org/v1\npath",
    ],
)
def test_bad_address(url):
    with pytest.raises(ValueError):
        service.save(custom(address=url))
    assert service.current() is None


def test_storage_and_origin_binding():
    item = service.save(custom())
    assert item.open_key() == FAKE
    assert FAKE not in repr(item) and FAKE not in json.dumps(model.probe())
    assert model.probe()["ready"] and not model.probe()["verified"]
    assert service.current() == item
    if os.name == "nt":
        assert FAKE.encode() not in service._path().read_bytes()
        with pytest.raises(ValueError):
            service.unseal(item.protected, item.provider, item.base + "/new")
    else:
        assert not service._path().exists()
    with pytest.raises(Conflict):
        service.save(custom())
    with pytest.raises(ValueError):
        service.save(
            custom(
                address="https://different.invalid/v1", key="", revision=item.revision
            )
        )
    assert service.current() == item
    saved = service.save(custom(model="other", key="", revision=item.revision))
    assert saved.revision != item.revision and saved.open_key() == FAKE
    with pytest.raises(Conflict):
        compat.runner(item)("fixture", Path.cwd(), "plain")
    service.forget(saved.revision)
    assert service.current() is None


def test_resource_directly_under_host():
    item = service.save(custom(address="https://example.org/responses"))
    assert item.url == "https://example.org/responses"
    assert service.current() == item
    assert item.public()["address"] == item.url


@pytest.mark.parametrize(
    "file",
    [
        "FROM wrong",
        "FROM python:3.12\nFROM wrong",
        "no base",
        "FROM python:3.12\n" + "x" * 131072,
        None,
    ],
    ids=["wrong", "multi", "missing", "large", "null"],
)
def test_bad_environment_response_not_written(tmp_path, file):
    workspace = tmp_path / "environment"
    workspace.mkdir()
    data = json.dumps(
        {
            "environment_plan": {
                "base_image": "python:3.12",
                "workdir": "/workspace",
                "build_context": ".",
                "smoke_commands": ["python --version"],
            },
            "dockerfile": file,
        }
    )
    with pytest.raises(compat.ModelError):
        compat._environment(data, workspace)
    assert not (workspace / "Dockerfile").exists()


def test_environment_corrects_unresolved_image_before_saving(tmp_path, monkeypatch):
    from types import SimpleNamespace
    workspace = tmp_path / "environment"
    workspace.mkdir()
    prompts = []
    def reply(item, prompt):
        prompts.append(prompt)
        assert not (workspace / "Dockerfile").exists()
        name = "${BASE}" if len(prompts) == 1 else "python:3.12"
        return json.dumps({"environment_plan": dict(base_image=name, workdir="/workspace",
                          build_context=".", smoke_commands=["python --version"]), "dockerfile":"FROM " + name})
    monkeypatch.setattr(compat, "check_active", lambda: SimpleNamespace(job=SimpleNamespace(log=lambda *a: None)))
    monkeypatch.setattr(compat.service, "checked", lambda revision: None)
    monkeypatch.setattr(compat, "request", reply)
    item = SimpleNamespace(revision="test", label="test")
    result = compat.runner(item)("prepare", workspace, "env-plan-test")
    assert "${BASE}" in prompts[1]
    assert json.loads(result)["base_image"] == "python:3.12"
    assert (workspace / "Dockerfile").read_text().strip() == "FROM python:3.12"


@pytest.mark.parametrize(
    ("provider", "protocol", "url"),
    [
        ("deepseek", "chat", "https://api.deepseek.com/chat/completions"),
        ("openai", "responses", "https://api.openai.com/v1/responses"),
        ("openai", "chat", "https://api.openai.com/v1/chat/completions"),
        ("custom", "responses", "https://api.example.org/v1/responses"),
        ("custom", "chat", "https://api.example.org/v1/chat/completions"),
    ],
)
def test_http_once(provider, protocol, url):
    config = service.save(custom(provider=provider, protocol=protocol, address=url))
    sent = []

    def respond(req):
        sent.append(str(req.url))
        assert req.headers["authorization"] == "Bearer " + FAKE
        data = json.loads(req.content)
        assert data["model"] == "custom-1"
        if protocol == "chat":
            assert data["messages"][-1]["content"] == "hello"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]
                },
            )
        assert not data["store"] and data["stream"]
        assert data["input"][0]["content"][0]["text"] == "hello"
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {"type": "reasoning", "text": "discard"},
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "OK"}],
                    },
                ],
            },
        )

    assert (
        compat.request(config, "hello", transport=httpx.MockTransport(respond)) == "OK"
    )
    assert sent == [url] and model.probe()["verified"]


@pytest.mark.parametrize(
    "code", [301, 400, 401, 402, 403, 404, 405, 408, 413, 422, 429, 500, 503]
)
def test_failed_requests_not_retried_or_reflected(code):
    item = service.save(custom())
    calls = []

    def failure(req):
        calls.append(str(req.url))
        return httpx.Response(
            code,
            headers={"location": "https://foreign.invalid/v1"},
            json={"error": {"message": FAKE}},
        )

    with pytest.raises(compat.ModelError) as exc:
        compat.request(item, "fixture", transport=httpx.MockTransport(failure))
    assert FAKE not in str(exc.value)
    assert calls == [item.url] and not service.verified(item)


@pytest.mark.parametrize(
    "text",
    [
        'data: {"choices":[{"delta":{"content":"O"}}]}\n\ndata: {"choices":[{"delta":{"content":"K"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
        'event: response.output_text.delta\ndata: {"delta":"OK"}\n\nevent: response.completed\ndata: {"response":{"status":"completed"}}\n\n',
        'data: {"type":"response.output_text.delta","delta":"OK"}\n\ndata: {"type":"response.completed","response":{"output_text":"OK"}}\n\n',
        '{"output_text":"OK"}',
    ],
)
def test_compatible_replies(text):
    assert compat.read_text(text.encode()) == "OK"


@pytest.mark.parametrize(
    "raw",
    [
        'data: {"type":"response.output_text.delta","delta":"partial"}\n\n',
        '{"status":"incomplete","output_text":"partial"}',
        '{"choices":[{"finish_reason":"length","message":{"content":"partial"}}]}',
        'data: {"type":"response.failed","response":{"error":{"message":"fail"}}}\n\n',
        '{"error":{"message":"private"}}',
        "Bad Gateway",
        "{}",
    ],
)
def test_incomplete_or_invalid(raw):
    with pytest.raises(compat.ModelError):
        compat.read_text(raw.encode())


@pytest.mark.parametrize(
    ("provider", "address", "url"),
    [
        ("openai", "https://api.openai.com/v1", "https://api.openai.com/v1/models"),
        ("deepseek", "https://api.deepseek.com", "https://api.deepseek.com/models"),
        (
            "custom",
            "https://example.invalid/gate/v1/responses",
            "https://example.invalid/gate/v1/models",
        ),
        (
            "custom",
            "https://example.invalid/gate/v1/chat/completions",
            "https://example.invalid/gate/v1/models",
        ),
    ],
)
def test_catalog_only_queries_selected_service(provider, address, url):
    item = service.for_listing(
        custom(
            provider=provider,
            address=address,
            model="",
            protocol="chat"
            if provider == "deepseek" or address.endswith("completions")
            else "responses",
        )
    )
    seen = []

    def send(req):
        assert req.method == "GET" and not req.content
        assert req.headers["Authorization"] == "Bearer " + FAKE
        seen.append(str(req.url))
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "test-b"},
                    {"id": "vendor/Model-A"},
                    {"id": "test-b"},
                    {"id": FAKE},
                    {"id": "<html>"},
                    {"id": None},
                    {"name": "ignored"},
                ]
            },
        )

    assert compat.list_models(item, transport=httpx.MockTransport(send)) == [
        "test-b",
        "vendor/Model-A",
    ]
    assert seen == [url]
    assert service.current() is None
    assert not service.verified(item)


@pytest.mark.parametrize(
    ("code", "body"),
    [
        (404, {}),
        (401, {}),
        (403, {}),
        (405, {}),
        (429, {}),
        (302, {}),
        (200, {"data": []}),
        (200, {"data": [{"id": "<invalid>"}]}),
        (200, {"error": FAKE}),
        (200, {"models": {}}),
    ],
)
def test_catalog_keeps_saved_configuration(code, body):
    old = service.save(custom())
    connection = service.for_listing(custom(model="", key="", revision=old.revision))
    calls = []

    def send(req):
        calls.append(req.method)
        return httpx.Response(
            code, headers={"Location": "https://other.invalid"}, json=body
        )

    with pytest.raises(compat.ModelError) as err:
        compat.list_models(connection, transport=httpx.MockTransport(send))
    assert calls == ["GET"] and FAKE not in str(err.value)
    assert service.current() == old
    with pytest.raises(ValueError):
        service.for_listing(
            custom(
                address="https://other.invalid", model="", key="", revision=old.revision
            )
        )


def test_loopback_server_and_agent_kwargs(tmp_path, monkeypatch):
    calls = []

    def fake(item, prompt, **options):
        calls.append((prompt, options))
        assert item.open_key() == FAKE
        service.mark_verified(item)
        return "OK"

    monkeypatch.setattr(compat, "request", fake)
    with Studio(
        0, root=tmp_path / "testjobs", evaluation=tmp_path / "samples"
    ) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}",
                trust_env=False,
                headers={"X-Paper2Run": "studio"},
            ) as client:
                assert (
                    client.post(
                        API + "save",
                        json=custom(),
                        headers={"Origin": "https://foreign.invalid"},
                    ).status_code
                    == 403
                )
                assert client.post(API + "save", json=custom()).status_code == 200
                setup = client.get("/api/setup")
                assert not calls and FAKE not in setup.text
                conn = setup.json()["model"]["connection"]
                revision = {"revision": conn["revision"]}
                assert client.post(API + "test", json=revision).status_code == 409
                assert (
                    client.post(
                        API + "test", json={**revision, "confirm": True}
                    ).status_code
                    == 200
                )
                assert calls == [(compat.TEST_PROMPT, {"testing": True})]
                assert client.get("/api/setup").json()["model"]["verified"]
                args = model.agent_kwargs()
                assert args["runner"]("fixture", tmp_path, "id") == "OK"
                assert "dsh_bin" not in args
                assert client.post(API + "forget", json=revision).status_code == 200
                assert service.current() is None
        finally:
            server.shutdown()
            thread.join(2)
