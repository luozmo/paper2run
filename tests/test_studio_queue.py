from app.studio import queueing as q


def test_statistics():
    p = {"count": 3, "aggregate": "mean", "spread": "sample"}
    assert q.summary([78, 80], p)["complete"] is False
    assert q.summary([78, 80, 82], p) == {"complete": True, "value": 80, "spread": 2}
    assert q.summary([80], dict(p, internal=True))["complete"]


def test_protocol():
    assert q.protocol({"metric": {"name": "10 次运行的平均测试准确率"}})["count"] == 10
    assert q.protocol({"metric": {"name": "第 100 轮测试准确率"}})["count"] == 1
    assert q.protocol({"metric": {"name": "MAE"}}, {"count": 5, "internal": True})[
        "internal"
    ]


import os
import pytest
from test_studio_model_flow import endpoint, pymupdf, _serve, REPO, ClientJob


@pytest.mark.skipif(not os.getenv("STUDIO_R4"), reason="offline browser")
def test_upload_queue(tmp_path, endpoint):
    from playwright.sync_api import sync_playwright

    base, _, _ = endpoint
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((30, 42), "Local test paper " + REPO)
        content = pdf.tobytes()
    with _serve(tmp_path / "jobs") as (client, jobs), sync_playwright() as engine:
        client.post(
            "/api/setup/model/save",
            json=dict(
                provider="custom",
                address=base,
                protocol="responses",
                model="example-test",
                key="isolated-fake-credential",
            ),
        ).raise_for_status()
        conn = client.get("/api/setup").json()["model"]["connection"]
        client.post(
            "/api/setup/model/test", json=dict(revision=conn["revision"], confirm=True)
        ).raise_for_status()
        key = client.post("/api/jobs/pdf", content=content).json()["id"]
        session = ClientJob(client, jobs, key, [])
        session.press("choose", REPO)
        session.resume(session.state("finished"))
        session.press("plan")
        waiting = session.state("waiting")
        b = engine.chromium.launch(channel="chrome")
        page = b.new_page(viewport={"width": 390, "height": 800})
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: print(error))
        page.goto(str(client.base_url) + "#/job/" + key)
        boxes = page.locator('[name="candidate"]')
        boxes.first.wait_for()
        assert boxes.count() == 2
        boxes.first.uncheck()
        assert page.locator("[data-action=approve]").is_disabled()
        page.locator("[data-click=queue-all]").click()
        assert session.job.current.done.wait(15)
        state = session.job.snapshot()
        assert state["queue"]["order"] == ["A", "B"]
        assert len(state["queue"]["rows"]) == 2
        page.reload()
        page.locator(".queue-item").first.wait_for()
        assert "暂时无法打开" not in page.locator("body").inner_text()
        assert (
            client.post(
                f"/api/jobs/{key}/decide",
                json=dict(action="approve", value="A", prompt=waiting["prompt"]["id"]),
            ).status_code
            == 409
        )
        b.close()
