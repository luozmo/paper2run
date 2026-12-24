"""Optional browser checks. Run with python -m app.studio.browser_check."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from playwright.sync_api import expect, sync_playwright

from app.config import ARTIFACTS_DIR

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
                click("导入记录" if kind == "json" else "选择文件")
            fc.value.set_files(payload)

        def record(data):
            home()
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
        click("本地环境")
        expect(page.locator("dialog")).to_contain_text("DSH")
        page.keyboard.press("Escape")
        click("选择实验")
        page.locator("input[value=B]").check()
        page.reload()
        expect(page.locator("input[value=B]")).to_be_checked()
        expect(page.locator("#chosen")).to_contain_text("第 2 组")
        shot("plan", True)
        submit()
        expect(page.locator(".outcome")).to_contain_text("达到论文目标")
        expect(page.locator(".numbers")).to_contain_text("0%")
        shot("result", True)
        with page.expect_download() as dl:
            page.locator('[href$="/files/plan"]').click()
        assert (
            json.loads(dl.value.path().read_text("utf-8"))["selected_experiment_id"]
            == "B"
        )
        checks.append("B 组选择、刷新、实算、导出和本地环境")
        click("再选一组")
        page.locator("input[value=D]").check()
        click("调整指标与容差")
        page.locator("dialog select").select_option("r2")
        page.locator("dialog input").fill("0.001")
        click("更新计划")
        expect(page.locator(".heading")).to_contain_text("第 2 版")
        expect(page.locator("input[value=D]")).to_be_checked()
        expect(page.locator("#chosen")).to_contain_text("第 4 组")
        submit()
        expect(page.locator(".outcome")).to_contain_text("未达到论文目标")
        checks.append("D 组改判据仍保留选择，严格容差未通过")
        plan = plan_for().model_dump(mode="json")
        plan["selected_experiment_id"] = "C"
        record(plan)
        expect(page.locator("input[value=C]")).to_be_checked()
        page.locator("input[value=B]").check()
        submit()
        expect(page.locator(".work")).to_contain_text("曲线分布")
        checks.append("已选 C 的外部计划导入后改选 B")
        record(fixture())
        expect(page.locator(".work")).to_contain_text("实验已运行，尚无复现结论")
        expect(page.locator(".work")).to_contain_text("模块未接入")
        shot("missing", True)
        record(fixture(True))
        expect(page.locator(".work")).to_contain_text("复现报告失败")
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
        click("选择实验")
        stop()
        checks.append("确认前停止")
        if server.benchmark():
            home()
            upload(str(server.evaluation / "papers/bert.pdf"), "pdf")
            expect(page.locator(".job-title")).to_contain_text("Language Understanding")
            expect(page.locator(".repo").first).to_contain_text("本地静态快照")
            shot("repo", True)
            click("获取并检查仓库")
            expect(page.locator(".work")).to_contain_text(
                "分析报告已生成", timeout=45000
            )
            shot("inspection", True)
            with page.expect_download() as dl:
                page.get_by_text("分析报告 · Word", exact=True).first.click()
            assert dl.value.path().read_bytes().startswith(b"PK")
            checks.append("真实 BERT PDF、固定快照静态检查和 Word 文件下载")
            home()
            page.locator('[data-id="resnet"]').click()
            expect(page.locator(".work")).to_contain_text("未找到候选")
            click("指定仓库")
            page.locator("dialog input").fill(
                "https://github.com/KaimingHe/deep-residual-networks"
            )
            click("加入候选")
            click("获取并检查仓库")
            expect(page.locator(".work")).to_contain_text(
                "分析报告已生成", timeout=45000
            )
            with page.expect_download() as dl:
                page.locator('[href$="/files/analysis"]').click()
            data = json.loads(dl.value.path().read_text("utf-8"))
            assert data["repo_candidates"] == [] and data["selected_repo_url"].endswith(
                "deep-residual-networks"
            )
            checks.append("真实 ResNet 手动补选，自动排名仍为空")
            page.get_by_role("link", name="评测集", exact=True).click()
            expect(page.locator("table")).to_be_visible()
            shot("evaluation", True)
            page.locator("tbody th a").last.click()
            expect(page.locator(".case-row").first).to_be_visible()
            shot("case", True)
            checks.append("评测概览和单篇明细")
        page.get_by_role("link", name="任务记录", exact=True).click()
        page.locator("#filter").select_option("stopped")
        expect(page.locator("#records .record")).to_have_count(1)
        page.locator("#filter").select_option("")
        page.locator("#query").fill("Graphs")
        expect(page.locator("#records .record")).to_have_count(4)
        shot("history", True)
        checks.append("历史搜索与筛选")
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
    base = ARTIFACTS_DIR / "studio-browser"
    base.mkdir(exist_ok=True, parents=True)
    directory = Path(mkdtemp(dir=base, prefix="run-"))
    print(directory, flush=True)
    with TemporaryDirectory() as tmp, Studio(0, root=Path(tmp)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            check(server, directory)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
