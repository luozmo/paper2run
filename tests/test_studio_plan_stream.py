import asyncio
import threading
from types import SimpleNamespace

import httpx
import pytest

from app.studio.provision.model_support import compat


@pytest.mark.parametrize("terminal", [
    b'data: {"type":"response.completed","response":{"status":"completed"}}',
    b'data: [DONE]',
    b'data: {"choices":[{"index":0,"finish_reason":"stop"}]}',
])
def test_terminal_without_http_close(monkeypatch, terminal):
    events = []
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b': heartbeat\r\n\r\ndata: {"type":"response.output_text.delta","delta":"OK"}\r\n\r\n'
            yield terminal[:4]
            yield terminal[4:] + b"\r\n\r"
            yield b"\n"
            pytest.fail("waited for HTTP close after terminal frame")

    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda req: httpx.Response(
        200, headers={"Content-Type": "text/event-stream; charset=utf-8"}, stream=Stream()
    ))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    job = SimpleNamespace(gate=threading.Lock(), state={"stage":"复现计划"},
                          log=lambda stage,msg: events.append(msg))
    run = SimpleNamespace(job=job, check=lambda:None)
    item = SimpleNamespace(open_key=lambda:"fake-key", model="example", protocol="responses",
                           stream=True, url="https://example.invalid/responses")
    assert asyncio.run(compat._request_job(run, item, "fixture")) == "OK"
    assert "收到结束信号" in events[-1] and "OK" not in events[-1]


def test_text_done_is_not_success_before_incomplete():
    reply = httpx.Response(200, headers={"content-type":"text/event-stream"})
    buf = compat.ReplyBuffer(reply)
    buf.feed(b'data: {"type":"response.output_text.done","text":"partial"}\n\n')
    assert not buf.terminal
    buf.feed(b'data: {"type":"response.incomplete"}\n\n')
    assert buf.terminal
    with pytest.raises(compat.ModelError, match="没有完整结束"):
        compat.read_text(bytes(buf.body))
