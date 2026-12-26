"""Optional browser checks. Run with python -m app.studio.browser_check."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from app.config import ARTIFACTS_DIR

from .provision import model, windows
from .provision.model_support import compat, service
from .quartet import plan_for
from .server import Studio


def fixture(failed=False):
    state = {
        "experiment_name": "对照记录 · 模拟日志",
        "status": "incomplete",
        "stages": [
            {"stage": "experiment", "status": "completed", "message": "仅模拟该状态"},
            {
                "stage": "metrics",
                "status": "not_configured",
                "message": "尚未装配指标提取器",
            },
            {"stage": "evaluation", "status": "skipped", "message": "无可用输入"},
        ],
        "experiment_run": {
            "status": "success",
            "exit_code": 0,
            "command": ["python", "test.py"],
        },
        "warnings": ["测试材料，无真实训练。"],
    }
    if failed:
        observed = {
            "name": "F1",
            "value": 88.5,
            "raw_text": "train F1: 88.5",
            "source": {"kind": "run_log", "locator": "fixture.txt"},
        }
        target = {
            "name": "F1",
            "paper_value": 88.5,
            "paper_value_text": "88.5",
            "evidence": [{"locator": "测试样例"}],
        }
        comparison = {
            "target": target,
            "observation": observed,
            "relative_error": 0,
            "within_tolerance": True,
            "status": "match",
            "reason": "模拟比较",
        }
        state.update(
            status="failed",
            stages=[
                state["stages"][0],
                {"stage": "report", "status": "failed", "message": "测试写入失败"},
            ],
            observations=[observed],
            verdict={
                "status": "reproduced",
                "comparisons": [comparison],
                "summary": "测试值等于目标",
            },
        )
    return state


def replay_series(page, server, directory, source):
    """Exercise a completed run in a temporary service without its repository."""
    import hashlib

    from .evaluation.series_evidence import publish
    from .jobs import JOB_ID, Job, save_json
    from .series import FILES, Series

    key = source.name
    job_dir = source.parents[1]
    if not JOB_ID.fullmatch(key) or not JOB_ID.fullmatch(job_dir.name):
        raise ValueError("需要一个已结束的实验批次目录。")
    record = json.loads((source / "record.json").read_text(encoding="utf-8"))
    state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
    target = server.jobs.root / job_dir.name
    batch = target / "series" / key
    assert not target.exists() and record["status"] == "completed"
    assert record["job"] == state["id"] == job_dir.name
    assert record["export"].startswith("verified-") and JOB_ID.fullmatch(
        record["export"][9:]
    )
    export = batch / record["export"]
    batch.mkdir(parents=True)
    publish(source / "raw", Job(job_dir, state), export)
    record["digests"] = {
        kind: hashlib.sha256((export / name).read_bytes()).hexdigest()
        for kind, (name, _) in FILES.items()
    }
    save_json(batch / "record.json", record)
    server.jobs.jobs[state["id"]] = Job(target, state)
    server.series = Series(server.jobs)
    page.reload()
    page.locator("#query").fill(state["title"])
    page.locator("#records").get_by_role("link", name=state["title"]).filter(
        has_text="已核验"
    ).click()
    expect(page.get_by_text("末轮测试误差", exact=True)).to_be_visible()
    for width in (1360, 768, 360, 320):
        page.set_viewport_size({"width": width, "height": 850})
        expect(page.locator(".series-table thead")).to_be_visible()
        expect(page.locator(".series-table tbody tr")).to_have_count(5)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
        )
        expect(page.locator("#metric-plot polyline")).to_have_count(2)
        page.screenshot(path=directory / f"replay-series-{width}.png", full_page=True)
    page.get_by_label("选择训练组").select_option("4")
    page.get_by_label("查看训练轮次").press("Home")
    expect(page.locator("#readout")).to_contain_text("第 1 轮")
    expect(page.locator("#indices")).to_contain_text("取点编号")
    page.reload()
    expect(page.locator("#readout")).to_contain_text("第 30 轮")
    for label, name in (
        ("逐轮数据 CSV", "epochs.csv"),
        ("离线报告", "index.html"),
        ("完整证据包 ZIP", "evidence.zip"),
    ):
        with page.expect_download() as download:
            page.get_by_role("link", name=label).click()
        assert download.value.path().read_bytes() == (export / name).read_bytes()
    page.set_viewport_size({"width": 1360, "height": 900})
    offline = target / "standalone.html"
    offline.write_bytes((export / "index.html").read_bytes())
    page.goto(offline.as_uri())
    expect(page.locator("body")).to_contain_text("0.0209")
    for label, name in (
        ("下载 150 轮记录", "epochs.csv"),
        ("运行汇总", "summary.json"),
        ("评估代码", "instrumentation.py"),
    ):
        with page.expect_download() as download:
            page.get_by_role("link", name=label).click()
        assert download.value.suggested_filename == name
        assert download.value.path().read_bytes() == (export / name).read_bytes()
    page.screenshot(path=directory / "replay-offline.png", full_page=True)


def model_form_check(page, shot, click):
    """Only run inside the temporary app profile created in main()."""
    expect(page.get_by_text("尚未设置", exact=True)).to_be_visible()
    expect(page.locator(".service-pick input:checked")).to_have_count(0)
    expect(page.locator(".legacy-model")).to_have_count(0)
    address = page.get_by_role("textbox", name="API 地址")
    expect(address).to_be_visible()
    page.get_by_text("DeepSeek 官方", exact=True).click()
    expect(address).to_have_value("https://api.deepseek.com")
    page.get_by_text("OpenAI 官方", exact=True).click()
    expect(page.get_by_role("link", name="获取官方密钥")).to_be_visible()
    expect(address).to_have_value("https://api.openai.com/v1")
    secret = page.locator("#service-secret")
    secret.fill("test-only-value")
    address.fill("https://example.invalid/api/v1/chat/completions")
    expect(secret).to_have_value("")
    expect(page.get_by_role("radio", name="自定义地址")).to_be_checked()
    expect(page.locator("#destination strong")).to_have_text(
        "https://example.invalid/api/v1/chat/completions"
    )
    protocol = page.get_by_role("combobox", name="接口类型")
    expect(protocol).to_have_value("chat")
    address.fill("https://example.invalid/api/v1/responses")
    expect(protocol).to_have_value("responses")
    secret.fill("isolated-test-credential")
    expect(page.get_by_role("textbox", name="模型名称")).to_have_value("")
    with patch.object(
        compat, "list_models", return_value=["demo-chat", "demo-small", "other-chat"]
    ) as listing:
        click("获取可用模型")
        expect(page.locator("#catalog-options button")).to_have_count(3)
        listing.assert_called_once()
        assert service.current() is None
        expect(page.get_by_role("textbox", name="模型名称")).to_have_value("")
        box = page.get_by_role("searchbox", name="筛选模型")
        box.fill("demo")
        expect(page.locator("#catalog-options button")).to_have_count(2)
        shot("custom-api", True)
        box.fill("SMALL")
        box.press("Enter")
        expect(page.get_by_role("textbox", name="模型名称")).to_have_value("demo-small")
        click("重新选择")
        expect(page.locator("#catalog-options button")).to_have_count(3)
        click("demo-chat")
        expect(page.get_by_role("textbox", name="模型名称")).to_have_value("demo-chat")
        listing.assert_called_once()
    with patch.object(
        compat, "list_models", side_effect=compat.ModelError("服务不提供列表")
    ):
        click("获取可用模型")
        expect(page.locator("#catalog-status")).to_contain_text("不提供列表")
        expect(page.get_by_role("textbox", name="模型名称")).to_have_value("demo-chat")
    with patch.object(
        compat, "request", side_effect=compat.ModelError(compat._status(408))
    ) as request:
        click("保存设置")
        expect(page.get_by_text("已保存 · 未测试", exact=True)).to_be_visible()
        request.assert_not_called()
        click("测试连接")
        expect(page.locator("#service-result")).to_contain_text("超时")
        request.assert_called_once()
        shot("api-timeout", True)
    page.reload()
    expect(address).to_have_value("https://example.invalid/api/v1")
    expect(secret).to_have_value("")
    expect(page.locator("#destination strong")).to_have_text(
        "https://example.invalid/api/v1/responses"
    )
    address.fill("https://other.invalid/v1")
    expect(page.get_by_role("button", name="测试连接")).to_be_hidden()
    expect(secret).to_have_attribute("required", "")
    click("取消修改")
    click("移除设置")
    click("确认移除")
    expect(page.get_by_text("尚未设置", exact=True)).to_be_visible()
    assert service.current() is None


def check(server, directory):
    root = f"http://127.0.0.1:{server.server_port}/"
    errors, checks = [], []
    with sync_playwright() as engine:
        chrome = engine.chromium.launch(channel="chrome")
        page = chrome.new_page(viewport={"width": 1360, "height": 900}, locale="zh-CN")
        page.set_default_timeout(6000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on(
            "console",
            lambda msg: errors.append(msg.text) if msg.type == "error" else None,
        )

        def shot(name, mobile=False):
            widths = (1360, 390) if mobile else (1360,)
            for w in widths:
                page.set_viewport_size(
                    {"width": w, "height": 900 if w == 1360 else 844}
                )
                page.evaluate("document.fonts.ready")
                page.screenshot(
                    path=directory / f"{name}-{w}.png",
                    full_page=True,
                    animations="disabled",
                )
                assert page.evaluate(
                    "document.documentElement.scrollWidth<=window.innerWidth"
                ), name
            page.set_viewport_size({"width": 1360, "height": 900})

        def home():
            page.goto(root + "#/")
            expect(page.locator("#drop")).to_be_visible()

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        def upload(payload, kind="json"):
            with page.expect_file_chooser() as fc:
                click("导入记录" if kind == "json" else "上传论文")
            fc.value.set_files(payload)

        def record(data):
            page.goto(root + "#/history")
            page.locator("#records").wait_for()
            upload(
                {
                    "name": "record.json",
                    "mimeType": "application/json",
                    "buffer": json.dumps(data, ensure_ascii=False).encode(),
                }
            )

        def submit():
            page.locator('[data-action="approve"]').click()

        def stop():
            click("停止任务")
            click("确认停止")
            expect(page.locator(".work")).to_contain_text("任务已停止")

        home()
        shot("home", True)
        assert page.get_by_text("安斯库姆四重奏").count() == 0
        page.get_by_role("link", name="设置", exact=True).click()
        expect(page.locator(".cap").first).to_be_visible()
        shot("settings", True)
        model_form_check(page, shot, click)
        checks.append(
            "模拟模型配置 · 3 个服务、协议切换、密钥留空、离线保存、超时和移除"
        )
        if page.locator('[data-id="install_docker"]').count():
            page.locator('[data-id="install_docker"]').click()
            expect(page.locator("dialog")).to_contain_text("Docker")
            shot("permission", True)
            click("暂不处理")
            assert server.setup.last == {}
        checks.append("设置入口与取消授权，未执行安装")
        plan = plan_for().model_dump(mode="json")
        plan["selected_experiment_id"] = "C"
        record(plan)
        expect(page.locator("input[name=candidate][value=C]")).to_be_checked()
        page.locator("input[name=compare][value=A]").check()
        page.locator("input[name=compare][value=B]").check()
        expect(page.locator("input[name=candidate][value=C]")).to_be_checked()
        click("并排对比")
        expect(page.locator(".experiment-matrix")).to_be_visible()
        shot("compare", True)
        click("选择第 2 项")
        expect(page.locator("input[name=candidate][value=B]")).to_be_checked()
        shot("selection", True)
        expect(page.locator('[data-action="approve"]')).to_be_visible()
        submit()
        expect(page.locator(".work")).to_contain_text("曲线分布")
        checks.append("已选 C 的外部计划导入后改选 B")
        record(fixture())
        expect(page.locator(".work")).to_contain_text("实验已运行，尚无复现结论")
        expect(page.locator(".work")).to_contain_text("模块未接入")
        shot("missing", True)
        record(fixture(True))
        expect(page.locator(".work")).to_contain_text("暂时无法判断")
        expect(page.locator(".work")).to_contain_text("训练标记")
        expect(page.locator(".work")).to_contain_text("导入实测值")
        shot("warning", True)
        checks.append("模拟成功无判定、报告失败和训练行提示")
        record({"unexpected": True})
        expect(page.locator(".work")).to_contain_text("文件与项目格式不一致")
        home()
        upload(
            {
                "name": "invalid.pdf",
                "mimeType": "application/pdf",
                "buffer": b"%PDF-1.7 invalid",
            },
            "pdf",
        )
        expect(page.locator(".work")).to_contain_text("无法打开 PDF")
        checks.append("非法 JSON 模型和损坏 PDF 可恢复")
        home()
        record(plan)
        stop()
        checks.append("确认前停止")
        if server.benchmark():
            home()
            upload(str(server.evaluation / "papers/bert.pdf"), "pdf")
            expect(page.locator(".job-title")).to_contain_text("Language Understanding")
            expect(page.locator(".repo").first).to_contain_text("已缓存")
            shot("repo", True)
            click("获取并检查仓库")
            expect(page.locator(".work")).to_contain_text(
                "本地基础分析报告", timeout=45000
            )
            shot("inspection", True)
            with page.expect_download() as dl:
                page.locator(".report-links").get_by_text("Word", exact=True).click()
            assert dl.value.path().read_bytes().startswith(b"PK")
            checks.append("真实 BERT PDF、固定快照静态检查和 Word 文件下载")
            home()
            upload(str(server.evaluation / "papers/resnet.pdf"), "pdf")
            expect(page.locator(".work")).to_contain_text("没有找到代码仓库")
            click("指定仓库")
            page.locator("dialog input").fill(
                "https://github.com/KaimingHe/deep-residual-networks"
            )
            click("加入候选")
            click("获取并检查仓库")
            expect(page.locator(".work")).to_contain_text(
                "本地基础分析报告", timeout=45000
            )
            with page.expect_download() as dl:
                page.locator("aside details").last.locator("summary").click()
                page.locator('[href$="/files/analysis"]').click()
            data = json.loads(dl.value.path().read_text("utf-8"))
            assert data["repo_candidates"] == [] and data["selected_repo_url"].endswith(
                "deep-residual-networks"
            )
            checks.append("真实 ResNet 手动补选，自动排名仍为空")
            home()
            page.locator('[data-id="ndp"]').click()
            expect(page.locator(".repo").first).to_contain_text("crisbodnar/ndp")
            click("获取并检查仓库")
            expect(page.locator(".setup-inline")).to_contain_text(
                "0.0209", timeout=45000
            )
            shot("sample", True)
            old = page.url
            settings = page.locator('.setup-inline a[href^="#/settings/"]')
            if settings.count():
                settings.click()
                page.get_by_text("返回论文任务", exact=True).first.click()
                expect(page.locator(".setup-inline")).to_contain_text("0.0209")
                assert page.url == old
            page.reload()
            expect(page.locator(".setup-inline")).to_be_visible()
            checks.append("NDP 真实示例、预置资料来源、延期和刷新")
            home()
            shot("recent", True)
        page.get_by_role("link", name="任务记录", exact=True).click()
        page.locator("#filter").select_option("stopped")
        expect(page.locator("#records .record")).to_have_count(1)
        page.locator("#filter").select_option("")
        page.locator("#query").fill("Graphs")
        expect(page.locator("#records .record")).to_have_count(2)
        shot("history", True)
        checks.append("历史搜索与筛选")
        if series := os.getenv("STUDIO_TEST_SERIES"):
            replay_series(page, server, directory, Path(series))
            checks.append(
                "回放已完成的实验 · 4 种宽度、轮次、刷新、3 项导出和离线查看，未执行训练"
            )
        assert not errors, errors
        (directory / "checks.json").write_text(
            json.dumps(
                {"browser": chrome.version, "checks": checks, "errors": errors},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        chrome.close()


def main():
    base = Path(os.getenv("STUDIO_TEST_OUTPUT", ARTIFACTS_DIR / "studio-browser"))
    base.mkdir(exist_ok=True, parents=True)
    directory = Path(mkdtemp(dir=base, prefix="run-"))
    print(directory, flush=True)
    with (
        TemporaryDirectory() as tmp,
        patch.object(model, "_root", return_value=Path(tmp) / "private"),
        patch.object(service, "_session", None),
        patch.object(service, "_verified", ""),
        patch.object(
            windows, "inventory", return_value=windows.Inventory(windows=False)
        ),
        Studio(
            0,
            root=Path(tmp),
            evaluation=Path(
                os.getenv("STUDIO_TEST_EVALUATION", Path(tmp) / "examples")
            ),
        ) as server,
    ):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            check(server, directory)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
