"""Opt-in live checks. Only fresh sandbox records; never a model account."""

from __future__ import annotations

import hashlib
import os
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp

import pytest

from app.models import PaperMetadata, PaperReport
from app.repo_inspection import RepositoryInspector
from app.reproduction import EnvironmentPlan, ReproductionPlan
from app.studio import restore
from app.studio.jobs import now, save_json
from app.studio.provision import model
from app.studio.provision.model_support import compat
from app.studio.server import Studio


@contextmanager
def workspace(monkeypatch, base, kind):
    from playwright.sync_api import sync_playwright

    def no_model(*args, **kwargs):
        pytest.fail("Live review may not request a model")

    monkeypatch.setattr(model, "_root", lambda: base / "private")
    monkeypatch.setattr(compat, "request", no_model)
    monkeypatch.setattr(compat, "list_models", no_model)
    monkeypatch.setattr("app.reproduction.agent._local_docker_images", list)
    with (
        Studio(0, root=base / "jobs", evaluation=base / "examples") as server,
        sync_playwright() as chrome,
    ):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = chrome.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1360, "height": 900}, locale="zh-CN")
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            yield server, page
            assert not errors, errors
        finally:
            if not page.is_closed():
                page.screenshot(path=base / (kind + "-last.png"), full_page=True)
            browser.close()
            server.shutdown()
            thread.join(3)


def shot(base, page, name):
    for width in (1360, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.screenshot(path=base / f"{name}-{width}.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
    page.set_viewport_size({"width": 1360, "height": 900})


def wait_state(server, seconds, *outcomes):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if server.jobs.jobs:
            job = next(iter(server.jobs.jobs.values()))
            state = job.snapshot()
            if state["status"] in outcomes:
                return job, state
            if state["status"] == "error":
                raise AssertionError((state["stage"], state["error"]))
        time.sleep(0.2)
    raise TimeoutError("stage did not finish")


@pytest.mark.skipif(
    not os.environ.get("STUDIO_PUBLIC_REVIEW"), reason="external public PDF only"
)
def test_public_static(monkeypatch):
    from playwright.sync_api import expect

    parent = Path(os.environ["STUDIO_PUBLIC_REVIEW"])
    base = Path(mkdtemp(dir=parent / "qa", prefix="public-"))
    print(base, flush=True)
    paper = parent / "sample-public.pdf"
    expected = os.environ["STUDIO_PUBLIC_REPO"]
    with workspace(monkeypatch, base, "paper") as (server, page):
        with page.expect_file_chooser() as picker:
            page.get_by_role("button", name="上传论文").click()
        picker.value.set_files(str(paper))
        expect(page.locator(".repo-row").first).to_be_visible(timeout=45000)
        first = page.locator(".repo-row input").first.get_attribute("value")
        shot(base, page, "public-repo")
        assert first.casefold() == expected.casefold()
        page.locator('[data-action="choose"]').click()
        expect(page.locator("#report-reader .report-overview")).to_be_visible(
            timeout=180000
        )
        job, state = wait_state(server, 10, "finished")
        assert state["checkpoint"] == "analysis"
        assert state["repository"].casefold() == expected.casefold()
        assert not (job.workspace / "reviewed.json").exists()
        shot(base, page, "public-report")
        for name in ("Word", "Markdown"):
            with page.expect_download() as download:
                page.locator(".report-links").get_by_text(name, exact=True).click()
            assert download.value.path().stat().st_size > 100
        page.get_by_role("link", name="连接模型服务").click()
        expect(page.locator("#service-form")).to_be_visible()
        assert page.get_by_text("检查 Docker 连接", exact=True).count() == 0
        page.get_by_role("link", name="返回论文任务", exact=True).first.click()
        expect(page.locator("#report-reader .report-overview")).to_be_visible()
        report = {
            "kind": "public paper, real static acquisition and report only",
            "pages": state["pages"],
            "paper_sha256": hashlib.sha256(paper.read_bytes()).hexdigest(),
            "repo": state["repository"],
            "checkout": state["checkout"],
            "title": state["title"],
            "dependencies": state["inspection"]["dependencies"],
            "manifests": state["inspection"]["manifests"],
            "model_calls": 0,
            "training": False,
            "exports": ["Word", "Markdown"],
        }
        save_json(base / "result.json", report)
        print(report, flush=True)


def generated_task(base):
    key = uuid.uuid4().hex[:16]
    job = base / "artifacts" / "studio" / key
    workspace = job / "workspace"
    env = workspace / "environment"
    planning = workspace / "planning"
    repo = job / "repositories" / "synthetic-regression"
    for folder in (env, planning, repo):
        folder.mkdir(parents=True)
    url = "https://github.com/example/synthetic-regression"
    (repo / "README.md").write_text(
        "# Straight line\n\n\x60\x60\x60bash\npython train.py --dataset lines\n\x60\x60\x60\n",
        encoding="utf8",
    )
    (repo / "train.py").write_text(
        "from statistics import mean\n"
        'from pathlib import Path\nPath("values.txt").write_text("-2,-1,0,1,2")\n'
        'xs = list(map(int,Path("values.txt").read_text().split(",")))\nys = [-5,-2,1,4,7]\n'
        "m = sum(x*(y-mean(ys)) for x,y in zip(xs,ys))/sum(x*x for x in xs)\n"
        "b = mean(ys)-m*mean(xs)\n"
        "print('test slope =', m)\nprint('intercept =', b)\n",
        encoding="utf8",
    )

    def git(*args):
        return subprocess.run(
            [
                "git",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=study@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "-C",
                str(repo),
                *args,
            ],
            check=True,
            text=True,
            capture_output=True,
        ).stdout.strip()

    git("init")
    git("remote", "add", "origin", url)
    git("add", "README.md", "train.py")
    git("commit", "-m", "Synthetic public test fixture")
    sha = git("rev-parse", "HEAD")
    inspection = RepositoryInspector().inspect(repo_url=url, repository_path=repo)
    paper = PaperReport(
        paper=PaperMetadata(title="Synthetic linear regression"),
        selected_repo_url=url,
        repo_inspection=inspection,
    )
    plan = ReproductionPlan(
        paper_title=paper.paper.title,
        repository_url=url,
        repository_status="unknown",
        experiment_name="Train linear regression",
        dataset="lines",
        dataset_plan={"mode": "repository"},
        metric={
            "name": "slope",
            "paper_value": 3,
            "paper_value_text": "3",
            "evidence": [{"locator": "synthetic linear equation"}],
        },
        tolerance_relative=0.01,
        tolerance_reason="Synthetic precision check",
        selection_reason="Synthetic CPU test",
        success_definition="fit the line",
        steps=[{"id": "fit", "goal": "estimate slope"}],
    )
    image = os.environ.get("STUDIO_FIXTURE_IMAGE", "python:3.12-slim")
    settings = EnvironmentPlan(
        base_image=image,
        workdir="/work",
        build_context="../../repositories/synthetic-regression",
        smoke_commands=["python --version"],
    )
    (env / "Dockerfile").write_text(
        f"FROM {image}\nWORKDIR /work\n", encoding="utf8", newline="\n"
    )
    save_json(env / "environment_plan.json", settings.model_dump(mode="json"))
    save_json(planning / "reproduction_plan.json", plan.model_dump(mode="json"))
    save_json(workspace / "result.json", paper.model_dump(mode="json"))
    stamp = now()
    state = {
        "schema": 1,
        "id": key,
        "title": paper.paper.title,
        "version": 1,
        "created": stamp,
        "updated": stamp,
        "status": "error",
        "stage": "环境准备",
        "source": "pdf",
        "checkpoint": "build",
        "analysis": True,
        "error": "Environment repair agent exceeded max steps",
        "repository": url,
        "folder": repo.name,
        "plan": plan.model_dump(mode="json"),
        "events": [
            {"at": stamp, "stage": "环境检查", "text": "跳过重复读取 repo/train.py"}
        ]
        * 6,
    }
    save_json(job / "state.json", state)
    return key, sha


@pytest.mark.skipif(
    not os.getenv("STUDIO_DOCKER_REVIEW"), reason="explicit real isolated Docker test"
)
def test_fresh_docker(monkeypatch):
    from playwright.sync_api import expect

    parent = Path(os.environ["STUDIO_DOCKER_REVIEW"])
    base = Path(mkdtemp(dir=parent / "qa", prefix="docker-"))
    print(base, flush=True)
    earlier = base / "synthetic-prior"
    key, revision = generated_task(earlier)
    monkeypatch.setattr(restore, "choose_folder", lambda: earlier)
    with workspace(monkeypatch, base, "build") as (server, page):
        page.get_by_role("link", name="任务记录", exact=True).click()
        page.get_by_role("button", name="接续旧任务").click()
        page.get_by_role("button", name="选择旧版目录").click()
        page.get_by_role("button", name="复制并打开").click()
        expect(page.locator(".resume-panel")).to_be_visible()
        shot(base, page, "legacy")
        page.get_by_role("button", name="核验仓库并继续").click()
        expect(page.locator('[data-action="build"]')).to_be_visible(timeout=30000)
        shot(base, page, "confirmed-scope")
        job = server.jobs.jobs[key]
        assert job.state["checkout"]["revision"] == revision
        assert not (job.workspace / "environment" / "build.log").exists()
        page.locator('[data-action="build"]').click()
        expect(page.locator('[data-action="run"], .resume-panel')).to_be_visible(
            timeout=270000
        )
        print(
            job.state["status"],
            job.state.get("build_progress"),
            job.state.get("blocker"),
            flush=True,
        )
        assert job.state.get("execution") and job.state["execution"]["command"] == [
            "python",
            "train.py",
            "--dataset",
            "lines",
        ]
        shot(base, page, "execution-approval")
        page.locator('[data-action="run"]').click()
        expect(page.locator(".outcome,.resume-panel")).to_be_visible(timeout=90000)
        _, state = wait_state(server, 60, "finished")
        result = state["result"]
        summary = {
            "kind": "simulated old task and plan, real local Git checkout, Docker, smoke, CPU fit and evaluator",
            "id": key,
            "revision": revision,
            "base": state["build_progress"],
            "image_tag": result["experiment_run"].get("image_tag"),
            "exit_code": result["experiment_run"]["exit_code"],
            "verdict": result["verdict"]["status"],
            "metric": result["verdict"]["comparisons"][0]["observation"]["value"],
        }
        print(summary, flush=True)
        save_json(base / "result.json", summary)
        assert (
            summary["exit_code"] == 0
            and summary["metric"] == 3
            and summary["verdict"] == "reproduced"
        )
        shot(base, page, "completed")
