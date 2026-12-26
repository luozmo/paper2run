"""Top-level links from other apps must open the workbench, never the settings API."""

import threading

import httpx

from app.studio.server import Studio


def test_external_navigation_to_home_preserves_api_boundaries(tmp_path):
    with Studio(0, root=tmp_path) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False,
                headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate",
                         "Sec-Fetch-Dest": "document"}
            ) as client:
                assert "Paper2Run" in client.get("/").raise_for_status().text
                assert client.get("/api/home").status_code == 403
                assert client.get("/", headers={"Sec-Fetch-Dest":"iframe"}).status_code == 403
                assert client.get("/", headers={"Host":"example.invalid"}).status_code == 403
                assert client.post("/api/setup/prepare", json={}, headers={"X-Paper2Run":"studio"}).status_code == 403
                assert client.get("/api/home", headers={"Sec-Fetch-Site":"same-origin"}).status_code == 200
        finally:
            server.shutdown()
            thread.join()


def test_expired_confirmation_cannot_start_install(tmp_path, monkeypatch):
    from app.studio.jobs import Conflict
    from app.studio.provision.manager import Setup
    from test_studio_setup import Local
    import pytest
    import time

    fake = Local()
    manager = Setup(tmp_path, engine=fake, provider=fake)
    prompt=manager.prepare("check_docker")
    future=time.monotonic()+121
    monkeypatch.setattr(time,"monotonic",lambda:future)
    with pytest.raises(Conflict,match="2 分钟"):
        manager.confirm("check_docker",prompt["ticket"])
    assert not fake.calls
