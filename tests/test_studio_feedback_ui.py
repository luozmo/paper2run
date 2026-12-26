"""Opt-in Chrome test of synthetic first-use and cross-version recovery, no remote APIs."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import mkdtemp

import pymupdf
import pytest
from test_studio_restore import fingerprints, seed
from test_studio_resume import _serve, fake_resume  # noqa: F401
from test_studio_team import REPO, mock_team  # noqa: F401

from app.studio import restore
from app.studio.provision import model

pytestmark = pytest.mark.skipif(
    not os.getenv("STUDIO_REVIEW_OUTPUT"),
    reason="requires an isolated Chrome test profile",
)


def _example(data):
    for name in ("train", "evaluate"):
        (data.repository / (name + ".py")).write_text(
            "print('fixture')", encoding="utf8"
        )
    (data.repository / "README.md").write_text(
        "# Synthetic experiment\n\n```bash\n"
        "python train.py --dataset plots\n"
        "python evaluate.py --dataset signs\n```",
        encoding="utf8",
    )
    (data.repository / "requirements.txt").write_text(
        "numpy==1.24.4\npandas==2.0.1\n", encoding="utf8"
    )
    data_dir = data.repository / "data"
    data_dir.mkdir()
    (data_dir / "B.csv").write_text("class,total\ncircle,2\n", encoding="utf8")
    first, second = data.plan["experiment_candidates"]
    first.update(experiment_name="训练 · 曲线回归", dataset="plots")
    first["metric"].update(name="MAE", paper_value=0.025, paper_value_text="0.025")
    second.update(experiment_name="评估 · 标记分类", dataset="signs")
    second["metric"].update(name="Accuracy", paper_value=0.87, paper_value_text="87%")
    data.plan.update(metric=first["metric"], experiment_name=first["experiment_name"])
    data.ready.update(actions={}, last={}, advice=None)
    data.ready["system"].update(action="", message="模拟环境", cli=True)
    for name in "ABCDE":
        (data.repository / (name + ".txt")).write_text(
            "synthetic-" + name, encoding="utf8"
        )
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((36, 68), "Synthetic Visual Recognition Study", fontsize=20)
        page.insert_text(
            (36, 115), "Our framework uses https://github.com/example/baseline."
        )
        page.insert_text(
            (36, 150), "See also https://github.com/example/awesome-articles."
        )
        second = pdf.new_page()
        second.insert_text(
            (36, 74), "x = y + z. Our code is available at " + REPO + "."
        )
        data.pdf = pdf.tobytes()


def test_review_and_restore_through_ui(tmp_path, request, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    monkeypatch.setattr(model, "_root", lambda: tmp_path / "private-qa-only")
    data = request.getfixturevalue("fake_resume")
    _example(data)
    output = Path(mkdtemp(dir=os.environ["STUDIO_REVIEW_OUTPUT"], prefix="feedback-"))
    print(output, flush=True)
    source = tmp_path / "older"
    _, key = seed(data, source)
    original = fingerprints(source)
    monkeypatch.setattr(restore, "choose_folder", lambda: source)
    mock_calls = len(data.turns)
    errors = []
    checks = []
    with _serve(tmp_path / "clean") as (http, jobs), sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1360, "height": 900}, locale="zh-CN")
        page.set_default_timeout(8500)
        page.on("pageerror", lambda err: errors.append(str(err)))

        def shot(name):
            for w in (1360, 390, 320):
                page.set_viewport_size({"width": w, "height": 840})
                page.screenshot(
                    path=output / f"{name}-{w}.png",
                    animations="disabled",
                    full_page=True,
                )
                assert page.evaluate(
                    "document.documentElement.scrollWidth<=window.innerWidth"
                ), (name, w)
            page.set_viewport_size({"width": 1360, "height": 900})

        def button(name):
            page.get_by_role("button", name=name, exact=True).click()

        def decide(action):
            page.locator(f'[data-action="{action}"]').click()

        def history():
            page.get_by_role("link", name="任务记录", exact=True).click()

        page.goto(str(http.base_url) + "#/history")
        button("接续旧任务")
        button("选择旧版目录")
        page.get_by_role("button", name="复制并打开").click()
        expect(page.locator(".resume-panel")).to_contain_text("已下载基础镜像")
        expect(page.locator(".resume-panel")).to_contain_text("训练尚未开始")
        assert (
            "Environment repair agent exceeded"
            not in page.locator(".work").inner_text()
        )
        shot("restored")
        with page.expect_download() as dl:
            page.get_by_role("link", name="导出脱敏诊断").click()
        diagnosis = json.loads(dl.value.path().read_bytes())
        assert diagnosis["counts"]["skipped"] == 6 and diagnosis["base"] == "pulled"
        assert len(data.turns) == mock_calls and not data.commands
        data.ready["system"].update(ready=False, message="模拟连接已断开")
        button("核验仓库并继续")
        expect(page.locator(".resume-panel")).to_contain_text("运行环境需要检查")
        assert not data.checks and not data.builds and len(data.turns) == mock_calls
        page.get_by_role("link", name="处理运行环境").click()
        expect(page.get_by_role("heading", name="准备本机运行环境")).to_be_visible()
        expect(page.locator("#model-settings")).to_have_count(0)
        expect(page.get_by_role("button", name="测试连接", exact=True)).to_have_count(0)
        shot("connection")
        data.ready["system"].update(ready=True, message="模拟连接已恢复")
        button("已处理，检查后继续")
        expect(page.locator(".work")).to_contain_text("核对构建方案")
        assert page.url.endswith("/job/" + key) and not data.builds and not data.checks
        assert len(data.turns) == mock_calls
        checks.append("模拟断连，运行设置中无模型测试，修复后返回同一任务的构建确认页")
        decide("build")
        expect(page.locator('[data-action="run"]')).to_be_visible()
        assert (
            len(data.turns) == mock_calls
            and len(data.builds) == 1
            and not data.commands
        )
        state = jobs.jobs[key].snapshot()
        if data.runner:
            assert state["execution"]["command"] == [
                "python",
                "evaluate.py",
                "--dataset",
                "signs",
            ]
        shot("restored-run")
        decide("finish")
        expect(page.locator('[data-click="resume"]')).to_be_visible()
        assert original == fingerprints(source)
        checks.append("合成旧目录复制、旧错误诊断、恢复到执行确认，无隐藏模型或训练")
        page.get_by_role("link", name="工作台", exact=True).first.click()
        with page.expect_file_chooser() as picker:
            button("上传论文")
        picker.value.set_files(
            {"name": "synthetic.pdf", "mimeType": "application/pdf", "buffer": data.pdf}
        )
        expect(page.locator(".repo").first).to_contain_text("论文作者提供的代码")
        expect(page.locator(".repo").first).to_contain_text("第 2 页")
        expect(page.locator(".other-repos")).to_contain_text("其他候选")
        shot("repository")
        decide("choose")
        preview = page.locator("#report-reader")
        expect(preview).to_contain_text("仓库声明 2 项依赖")
        expect(preview).to_contain_text("暂无可对照的参数条目")
        assert not preview.locator("script,img,iframe").count()
        shot("report")
        preview.get_by_text("依赖与环境", exact=True).click()
        expect(preview).to_contain_text("pandas")
        shot("evidence")
        checks.append("合成 PDF、作者链接原句和页码、内嵌 Markdown、依赖口径")
        page.locator('[data-click="resume"]').click()
        decide("plan")
        expect(page.locator("#experiment-list")).to_contain_text("曲线回归")
        page.locator(".experiment-more summary").nth(2).click()
        expect(page.locator("input[name=candidate][value=A]")).to_be_checked()
        page.locator("input[name=candidate][value=B]").check()
        expect(page.locator("#chosen")).to_contain_text("已找到 1 个文件")
        shot("purpose")
        decide("approve")
        decide("environment")
        data.failed_builds = len(data.builds) + 1
        data.actions = [
            {"action": "read_file", "path": "repo/" + n + ".txt"} for n in "ABCDEABCABC"
        ]
        decide("build")
        expect(page.locator('[data-action="repair"]')).to_be_visible()
        shot("repair-consent")
        decide("repair")
        expect(page.locator(".resume-panel")).to_contain_text("停止本轮模型请求")
        shot("loop-stop")
        assert not data.commands
        checks.append("就地说明与切换实验、已有数据、模型修复单独确认、跨步重复停止")
        history()
        expect(page.locator("#records .record")).to_have_count(2)
        assert not errors, errors
        (output / "checks.json").write_text(
            json.dumps(
                {
                    "source": "generated fixtures only",
                    "browser": browser.version,
                    "checks": checks,
                    "errors": errors,
                    "real_model_calls": 0,
                    "real_builds": 0,
                    "measured_runs": 0,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf8",
        )
        browser.close()
