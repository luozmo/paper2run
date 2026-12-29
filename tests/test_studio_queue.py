from app.studio import queueing as q


def test_statistics():
    p = {"count": 3, "aggregate": "mean", "spread": "sample"}
    assert q.summary([78, 80], p)["complete"] is False
    assert q.summary([78, 80, 82], p) == {"complete": True, "value": 80, "spread": 2}
    assert q.summary([80], dict(p, internal=True))["complete"]


def test_only_current_selection_can_run_after_stop():
    plan = {"experiment_candidates": [
        {"candidate_id": k, "metric": {"name": "accuracy"}} for k in ("A", "B", "C")
    ]}
    state = dict(source="pdf", status="running", plan=plan)
    queue = state["queue"] = q.new_queue(state, ["A", "B", "C"])
    queue["rows"]["A"].update(status="running", current=8, runs=[{"value":1}]*7)
    queue["rows"]["B"].update(status="running", current=1)
    queue.update(current="B", order=["B", "C"])
    rows = q.view(state)["rows"]
    assert [r["status"] for r in rows] == ["paused","running","pending"]
    assert rows[0]["current"] is None and len(rows[0]["runs"]) == 7
    next_queue = q.new_queue(state, ["B"])
    assert next_queue["order"] == ["B"]
    assert next_queue["rows"]["A"]["status"] == "paused"
    assert next_queue["rows"]["A"]["current"] is None
    assert len(next_queue["rows"]["A"]["runs"]) == 7
    assert next_queue["rows"]["C"]["status"] == "paused"
    assert next_queue["rows"]["B"]["current"] is None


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
@pytest.mark.parametrize("scenario", ["single", "switch", "remove", "empty", "midrun"])
def test_upload_queue(tmp_path, endpoint, monkeypatch, scenario):
    from app.studio import queueing
    from app.studio.provision import windows
    from unittest.mock import Mock
    from playwright.sync_api import sync_playwright

    base, _, replies = endpoint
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
        if scenario == "single":
            browser = engine.chromium.launch(channel="chrome")
            try:
                preview = browser.new_page()
                session.state("waiting")
                for suffix in ("", "/environment", "/results"):
                    preview.goto("about:blank")
                    preview.goto(str(client.base_url) + "#/job/" + key + suffix)
                    preview.locator(".pipeline").wait_for(timeout=5000)
                    assert preview.locator(".pipeline a").count() == 0
                    assert preview.locator(".pipeline [aria-disabled=true]").count() == 4
                    assert preview.locator(".work").get_attribute("data-stage") == "0"
            finally:
                browser.close()
        session.press("choose", REPO)
        session.resume(session.state("finished"))
        session.press("plan")
        waiting = session.state("waiting")
        b = engine.chromium.launch(channel="chrome")
        page = b.new_page(viewport={"width": 390 if scenario in ("single","remove") else 1280, "height": 800})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(str(client.base_url) + "#/job/" + key)
        results_link = page.locator('.pipeline a[href$="/results"]')
        run_link = page.locator('.pipeline a[href$="/run"]')
        results_page = page.locator(".results-page")
        boxes = page.locator('[name="candidate"]')
        boxes.first.wait_for()
        assert boxes.count() == 2
        assert page.locator(".pipeline a").all_text_contents() == ["1论文分析"]
        assert "论文目标" not in page.locator("#experiment-list").inner_text()
        limit = page.locator("#experiment-minutes")
        assert limit.input_value() == "60"
        assert limit.locator("option").count() == 5
        limit.select_option("10")
        if scenario == "single":
            boxes.first.uncheck()
            boxes.last.check()
            page.locator('.pipeline a[href$="/analysis"]').click()
            page.locator(".reader").wait_for()
            assert not page.locator("[data-action=approve]").count()
            page.locator(".pipeline li").nth(1).locator("a").click()
            boxes.first.wait_for()
            assert not boxes.first.is_checked() and boxes.last.is_checked()
            assert limit.input_value() == "10"
            boxes.last.uncheck()
            boxes.first.check()
        import json
        replies.extend([json.dumps(dict(
            metrics=[], expected_outputs=["图表"], steps=[dict(id="1",goal="test")],
            success_definition="curve", tolerance_relative=0.01,
            tolerance_reason="not used", repetitions=dict(count=1)
        ))] * 2)
        boxes.first.uncheck()
        assert page.locator("[data-action=approve]").is_disabled()
        monkeypatch.setattr(windows, "probe", lambda: dict(
            ready=False, action="check_docker", cli=True, restart_required=False,
            label="检查 Docker 连接", detail="检查本机连接",
        ))
        issue = "等待了 2 分钟，Docker 仍未就绪。"
        ensure = Mock(side_effect=["", "", ""] if scenario=="midrun" else [issue, "", ""])
        monkeypatch.setattr(windows, "ensure_local", ensure)
        ran = []
        import threading
        entered, release = threading.Event(), threading.Event()
        def run_item(parent, child, plan, context, setup, agent, queue, row):
            ran.append(row["id"])
            if scenario=="midrun" and len(ran)==1:
                row["agent_progress"]="正在核实绘图依赖。"
                row["runs"]=[dict(value=76.54,unit="%")]
                row["policy"].update(known=True,count=2,aggregate="mean")
                row["current"]=2
                queueing._save_queue(parent,queue)
                entered.set()
                assert release.wait(15)
                queueing._save_queue(parent,queue)
                assert queue["pause"]
                row.update(status="paused",current=None)
                return
            row["status"] = "done"
            row.update(runs=[dict(value=76.54, unit="%")], summary=dict(value=76.54),
                       verdict="实验条件需要核实")
        monkeypatch.setattr(queueing, "_run_item", run_item)
        from app.studio import manuscript
        original_write = manuscript.write
        def write_report(job, runner):
            def author(prompt, workspace, session_id):
                assert prompt.startswith("PAPER_REPRODUCTION_MANUSCRIPT")
                groups = list(json.loads(prompt.splitlines()[-1])["groups"])
                return json.dumps(dict(title="复现实验", abstract="单次运行", conclusion="整体发现",
                                       sections=[dict(heading="比较", paragraphs=["单次记录"], groups=groups)],
                                       gaps={}))
            original_write(job, author)
        monkeypatch.setattr(manuscript, "write", write_report)
        assert not page.locator(".ai-budget, #paper-limit, #item-limit").count()
        page.locator("[data-click=queue-all]").click()
        if scenario=="midrun":
            assert entered.wait(5)
            try:
                page.reload()
                page.locator("[data-click=queue-pause]").wait_for()
                assert "正在核实绘图依赖" in page.locator(".agent-progress").inner_text()
                assert not page.locator("[data-click=queue-remove]").count()
                assert "第 1 项，共" not in page.locator(".queue").inner_text()
                assert page.locator(".queue-order li").count()==2
                version=session.job.snapshot()["version"]
                page.locator('.pipeline a[href$="/plan"]').click()
                page.locator(".plan-record").first.wait_for()
                assert page.locator(".pipeline li").nth(3).locator("i").count() == 1
                assert not page.locator("[data-action=approve], [name=candidate]").count()
                results_link.click()
                results_page.wait_for()
                assert results_page.locator(".queue-item").count() == 1
                assert "部分结果" in results_page.inner_text()
                assert not results_page.locator("[data-click]").count()
                page.reload()
                results_page.wait_for()
                run_link.click()
                page.locator("[data-click=queue-pause]").wait_for()
                assert session.job.snapshot()["version"] == version
                assert client.post(f"/api/jobs/{key}/queue",json=dict(action="remove",ids=["E1"],version=version)).status_code==409
                page.locator("[data-click=queue-pause]").click()
                assert session.job.snapshot()["queue"]["pause"]
            finally:
                release.set()
            assert session.job.current.done.wait(10)
            page.reload()
            assert "正在核实绘图依赖" in page.locator(".agent-progress").inner_text()
            page.locator('[data-click=queue-remove][data-id=E1]').click()
            page.locator('[data-click=queue-remove][data-id=E1]').wait_for(state="detached")
            page.reload()
            page.locator(".queue-item").first.wait_for()
            assert "已保留进度" in page.locator(".queue-item").first.inner_text()
            assert "1 / 2 次" in page.locator(".queue-item").first.inner_text()
            assert session.job.snapshot()["queue"]["order"]==["E2"]
            page.locator("[data-click=queue-resume]").click()
            results_page.wait_for()
            assert results_page.locator(".queue-item").count() == 2
            run_link.click()
            page.get_by_text("已完成 1 / 2 项").wait_for()
            assert ran==["E1","E2"]
            saved=session.job.snapshot()["queue"]["rows"]["E1"]
            assert saved["runs"]==[dict(value=76.54,unit="%")]
            assert not page.locator("[data-click=queue-resume]").count()
            assert not errors
            b.close()
            return
        assert session.job.current.done.wait(15)
        state = session.job.snapshot()
        assert state["queue"]["order"] == ["E1", "E2"]
        assert "model_call_limit" not in state
        assert "experiment_call_limit" not in state
        assert len(state["queue"]["rows"]) == 2
        assert state["queue"]["phase"] == "paused", state.get("error")
        assert not ran and ensure.call_count == 1
        page.reload()
        page.locator(".queue-item").first.wait_for()
        assert not page.locator(".ai-budget, .ai-used").count()
        assert "暂时无法打开" not in page.locator("body").inner_text()
        alert = page.locator(".queue [role=alert]").filter(has_text=issue)
        alert.wait_for()
        start=page.locator("[data-click=queue-start]")
        picks=page.locator("[name=queue-pick]")
        remove=page.locator("[data-click=queue-remove]")
        assert start.is_disabled()
        assert limit.input_value() == "10"
        assert remove.count()==2
        assert results_link.count() == 0
        assert not page.locator("[name=queue-pick]:checked").count()
        if scenario in ("remove","empty"):
            with page.expect_request("**/queue") as removed:
                remove.first.click()
            page.locator('[data-click=queue-remove][data-id=E1]').wait_for(state="detached")
            assert client.post(f"/api/jobs/{key}/queue",json=removed.value.post_data_json).status_code==409
            page.reload()
            remove.first.wait_for()
            assert remove.count()==1 and remove.first.get_attribute("data-id")=="E2"
            assert not ran
            if scenario=="empty":
                remove.first.click()
                page.locator(".queue-order").wait_for(state="detached")
                page.reload()
                picks.first.wait_for()
                assert not page.locator("[data-click=queue-resume]").count()
                assert not ran and start.is_disabled()
        if scenario=="single":
            picks.first.check()
        elif scenario!="remove":
            picks.last.check()
            assert "（1）" in start.inner_text()
        limit.select_option("120")
        with page.expect_request("**/queue") as single:
            if scenario=="single":
                page.locator("[data-click=queue-one]").last.click()
            elif scenario=="remove":
                page.locator("[data-click=queue-resume]").click()
            else:
                start.click()
        assert single.value.post_data_json["experiment_minutes"] == 120
        if scenario!="remove":
            assert single.value.post_data_json["ids"] == ["E2"]
        if scenario in ("remove", "empty"):
            results_page.wait_for()
            assert results_page.locator(".queue-item").count() == 1
            run_link.click()
        page.get_by_text("已完成 1 / 2 项").wait_for()
        assert ran == ["E2"]
        page.reload()
        start.wait_for()
        assert start.is_disabled()
        assert limit.input_value() == "120"
        picks.first.check()
        limit.select_option("30")
        page.locator('.pipeline a[href$="/environment"]').click()
        page.locator(".environment-page").wait_for()
        page.locator('.pipeline a[href$="/plan"]').click()
        page.locator(".plan-record").first.wait_for()
        assert page.locator(".plan-record").count() == 2
        assert not page.locator(".work button, .work input[type=checkbox]").count()
        run_link.click()
        start.wait_for()
        assert picks.first.is_checked() and limit.input_value() == "30"
        results_link.click()
        results_page.wait_for()
        assert results_page.locator(".queue-item").count() == 1
        page.go_back()
        start.wait_for()
        assert picks.first.is_checked() and limit.input_value() == "30"
        assert ran == ["E2"]
        picks.first.uncheck()
        if scenario in ("single","switch"):
            assert remove.count()==1 and remove.first.get_attribute("data-id")=="E1"
            assert not page.locator("[name=queue-pick]:checked").count()
            page.locator("[data-click=queue-resume]").click()
        else:
            assert not remove.count()
            picks.first.check()
            start.click()
        results_page.wait_for()
        run_link.click()
        page.get_by_text("已完成 2 / 2 项").wait_for()
        assert ran == ["E2", "E1"]
        row = page.locator(".queue-item").first
        assert "76.54" not in row.inner_text()
        assert "实验条件需要核实" not in row.inner_text()
        row.get_by_text("查看结果", exact=True).click()
        assert "76.54%" in row.inner_text()
        assert "实验条件需要核实" not in row.inner_text()
        assert "未取得的论文指标" not in row.inner_text()
        assert "实测值" in row.inner_text()
        page.locator(".results-link").click()
        results_page.wait_for()
        assert results_page.locator(".queue-item").count() == 2
        assert "76.54%" in row.inner_text()
        assert page.locator(".result-downloads a").count()==2
        import zipfile
        from docx import Document
        with page.expect_download() as report:
            page.locator(".result-downloads a").first.click()
        assert any("整体发现" in p.text for p in Document(report.value.path()).paragraphs)
        with page.expect_download() as bundle:
            page.locator(".result-downloads a").last.click()
        with zipfile.ZipFile(bundle.value.path()) as archive:
            assert archive.read("measurements.csv").count(b"76.54") == 2
        row.locator(".queue-records summary").click()
        assert row.locator(".queue-records .spread").count() == 1
        assert not alert.count()
        assert page.get_by_role("complementary").get_by_text(issue).count() == 1
        assert (
            client.post(
                f"/api/jobs/{key}/decide",
                json=dict(action="approve", value="E1", prompt=waiting["prompt"]["id"]),
            ).status_code
            == 409
        )
        assert not errors
        b.close()
