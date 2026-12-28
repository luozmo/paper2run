import json
import os
import tempfile
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from app.studio import agent_sources, dataset_storage as storage
from test_studio_agent_run import session

ACTION = {
    "url": "https://raw.githubusercontent.com/demo/data/master/train.txt",
    "save": "train.txt",
}


def fake_source(monkeypatch, content=b"sample"):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=content))
    client = httpx.Client
    monkeypatch.setattr(
        agent_sources.httpx, "Client", lambda **kw: client(transport=transport, **kw)
    )


def test_storage_block_stops_model_and_resume_before_call(tmp_path, monkeypatch):
    fake_source(monkeypatch)
    monkeypatch.setattr(storage, "alternatives", lambda: [])
    monkeypatch.setattr(storage, "room", lambda path: 0)
    monkeypatch.setattr(agent_sources, "room", lambda path: 0)
    agent = Mock()
    agent.run_agent_turn.return_value = json.dumps(
        {"tools": [ACTION, {"read": "score.py"}]}
    )
    first = session(tmp_path, monkeypatch, agent)
    with pytest.raises(storage.StorageBlocked, match="本机磁盘"):
        first.measure({}, 0)
    assert len(first.history) == 1
    second = session(tmp_path, monkeypatch, agent)
    with pytest.raises(storage.StorageBlocked):
        second.measure({}, 0)
    agent.run_agent_turn.assert_called_once()
    monkeypatch.setattr(storage, "room", lambda path: 5000)
    monkeypatch.setattr(agent_sources, "room", lambda path: 5000)
    second.resume_downloads()
    assert (second.root / "train.txt").read_bytes() == b"sample"
    agent.run_agent_turn.assert_called_once()


def test_reject_untrusted_marker(tmp_path):
    store = storage.DatasetStore(tmp_path, print)
    store.marker.write_text(json.dumps(str(tmp_path)))
    with pytest.raises(storage.StorageBlocked):
        storage.DatasetStore(tmp_path, print)


def test_midstream_shortage_cleans_partial_file(tmp_path, monkeypatch):
    fake_source(monkeypatch, b"x" * (512 * 1024))
    store = storage.DatasetStore(tmp_path, print)
    monkeypatch.setattr(storage, "alternatives", lambda: [])
    monkeypatch.setattr(storage, "room", lambda path: 1024**2)
    monkeypatch.setattr(agent_sources, "room", Mock(side_effect=[1024**2, 1024**2, 0]))
    with pytest.raises(storage.StorageBlocked):
        agent_sources.fetch(ACTION, store, lambda: None)
    assert not list(store.root.iterdir())


@pytest.mark.skipif(
    not os.getenv("P2R_TEST_DISK"), reason="needs a second local disk for Docker"
)
def test_real_second_drive(tmp_path, monkeypatch):
    from app.studio.provision import windows

    fake_source(monkeypatch)
    with tempfile.TemporaryDirectory(dir=os.environ["P2R_TEST_DISK"]) as tmp:
        base = Path(tmp).resolve()
        monkeypatch.setattr(storage, "alternatives", lambda: [base])
        room = storage.room
        monkeypatch.setattr(
            storage,
            "room",
            lambda path: room(path) if path.is_relative_to(base) else -1,
        )
        agent = Mock()
        image = os.environ["P2R_TEST_IMAGE"]
        s = session(tmp_path, monkeypatch, agent, image, windows.docker_bin())
        (s.root / "prior.txt").write_text("prior")
        s.fetch(ACTION)
        assert s.root.parent == base
        other = session(tmp_path, monkeypatch, agent, image, windows.docker_bin())
        assert other.root == s.root
        other.run(
            {
                "python": "print(open('/datasets/train.txt').read(),open('/datasets/prior.txt').read())"
            },
            {},
            0,
        )
        assert other.last["status"] == "success", other.last
        assert "sample prior" in other.last["stdout"]
        agent.run_agent_turn.assert_not_called()
