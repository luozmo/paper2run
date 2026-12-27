"""Independent dynamic loader. Expected answers stay outside the project."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.studio import data_inputs, input_observer, input_tools, team, papers
from app.studio.jobs import Jobs, save_json
from test_studio_round2 import task, script
from test_studio_team import _reply, _at
from test_studio_round3 import endpoint


def project(base, gain=2, last=9, other=80, timeout=None):
    key, folder = task(base)
    repo = folder / "repositories/synthetic-regression"
    src = repo / "study"
    script(
        src,
        "main.py",
        """
import argparse
from routes import select
p = argparse.ArgumentParser()
p.add_argument('--shop')
p.add_argument('--mode')
args = p.parse_args()
values, train, test, gain = select(args.shop, args.mode)
prediction = sum(values[i] * gain for i in train) / len(train)
score = sum(abs(values[i]*gain-prediction) for i in test) / len(test)
print('prediction', prediction, 'training', train, 'evaluation', test)
print('test MAE =', score)
""",
    )
    script(
        src,
        "routes.py",
        """
from pathlib import Path
from loader import read_group
def select(shop, mode):
    root = next(p for p in Path('../stores').iterdir() if p.name == shop)
    return read_group(root, mode)
""",
    )
    script(
        src,
        "loader.py",
        """
def read_group(root, mode):
    values = []
    for part in (8, 1):
        values.extend((root / f'block-{part}.bin').read_bytes())
    train = list((root / 'train.idx').read_bytes())
    test = list((root / 'test.idx').read_bytes())
    gain = (root / 'adjust.bin').read_bytes()[0] if mode == 'scaled' else 1
    return values, train, test, gain
""",
    )
    script(
        repo,
        "DATA.md",
        "CC0. Daily orders, days 1 and 2 for training, 3 and 4 for testing. Apply the scaling factor before prediction and evaluation.",
    )
    names = ["block-8.bin", "block-1.bin", "train.idx", "test.idx", "adjust.bin"]
    for shop, values in [("jade", [1, 3, 7, last]), ("amber", [other, 20, 30, 40])]:
        root = repo / "stores" / shop
        root.mkdir(parents=True)
        for name, data in zip(names, [values[:2], values[2:], [0, 1], [2, 3], [gain]]):
            (root / name).write_bytes(bytes(data))
    planning = folder / "workspace/planning"
    state = json.loads((folder / "state.json").read_bytes())
    plan = state["plan"]
    plan["dataset"] = "Daily orders"
    plan["metric"].update(name="MAE", paper_value=12, paper_value_text="12")
    plan["metric"]["evidence"] = [{"locator": "Daily orders, days 3 and 4, single run"}]
    plan = team.ReproductionPlan.model_validate(plan).model_dump(mode="json")
    state["plan"] = plan
    spec = json.loads((planning / "spec.json").read_bytes())
    if timeout is not None:
        spec["timeout_seconds"] = timeout
    spec.update(
        experiment_subdir="study",
        experiment_command=["python", "main.py", "--shop", "jade", "--mode", "scaled"],
        metric_targets=[plan["metric"]],
    )
    save_json(planning / "reproduction_plan.json", plan)
    save_json(planning / "spec.json", spec)
    state.update(
        status="finished",
        prompt=None,
        spec_digest=hashlib.sha256((planning / "spec.json").read_bytes()).hexdigest(),
    )
    save_json(folder / "state.json", state)
    return (
        key,
        repo,
        team.ExperimentSpec.model_validate(spec),
        ["stores/jade/" + n for n in names],
    )


def test_score_variation_does_not_imply_wrong_inputs(tmp_path):
    trial = dict(paths=["raw"], values={"score": 12})
    actual = dict(paths=["raw"], values={"score": 13})
    assert input_observer.compare_usage(tmp_path, trial, actual, None, None) == "unproven"


def test_baseline(tmp_path):
    _, repo, spec, paths = project(tmp_path)
    initial = data_inputs.inspect_inputs(
        repo, spec.experiment_command, spec.experiment_subdir, spec.workdir
    )
    second = input_tools.replay(repo, spec)
    print(
        "initial",
        initial.unknown,
        initial.paths,
        initial.unresolved,
        "replay",
        second.unknown,
        second.paths,
        second.unresolved,
    )
    assert initial.unknown and second.unknown
    assert all((repo / p).stat().st_size for p in paths)
    _, error = input_tools.verify(
        repo, spec, paths, initial, observation={"paths": paths[1:-1]}
    )
    assert error["code"] == "partial_observation"
    assert (
        input_tools.verify(repo, spec, paths, initial)[1]["code"]
        == "unresolved_selector"
    )


@pytest.mark.skipif(not os.getenv("STUDIO_R4"), reason="isolated Docker")
@pytest.mark.parametrize(
    "gain,last,other,expected",
    [(2, 9, 80, 12), (3, 9, 80, 18), (2, 13, 80, 16), (2, 9, 55, 12)],
)
def test_run(tmp_path, monkeypatch, gain, last, other, expected):
    from app.studio.provision import model

    monkeypatch.setattr(model, "_root", lambda: tmp_path / "no-model")
    key, repo, spec, paths = project(tmp_path, gain, last, other)
    subprocess.run(["docker", "tag", "python:3.12-slim", spec.image_tag], check=True)
    setup = SimpleNamespace(
        view=lambda **kw: dict(system=dict(ready=True), model=dict(ready=False)),
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    jobs = Jobs(tmp_path / "artifacts/studio")
    job = jobs.jobs[key]
    job.update(investigation={"calls": 6, "paused": True})
    jobs.resume(
        job,
        job.state["version"],
        lambda j: papers.resume(j, tmp_path, setup),
        start_experiment=True,
    )
    assert job.current.done.wait(45)
    print(job.state["status"], job.state["error"], job.state.get("paused_reason"))
    result = job.state["result"]
    assert job.state["investigation"]["calls"] == 6
    assert result["observations"][0]["value"] == expected
    assert result["verdict"]["status"] == (
        "reproduced" if expected == 12 else "not_reproduced"
    )
    obs = job.state["investigation"]["observed"]
    assert obs["paths"] == paths
    for bad in (
        paths[:-1],
        paths[::-1],
        [p.replace("jade", "amber") for p in paths],
        paths[:2] + [paths[3], paths[2], paths[4]],
    ):
        assert (
            input_tools.verify(
                repo, spec, bad, input_tools.replay(repo, spec), observation=obs
            )[1]["code"]
            == "read_mismatch"
        )
    assert "MAE" in (job.workspace / "report/report.md").read_text(encoding="utf8")


@pytest.mark.skipif(not os.getenv("STUDIO_R4"), reason="isolated Docker")
@pytest.mark.parametrize("case", [
    "swapped", "missing", "unproven", "agent", "opaque", "mixed", "mixed_agent", "slow", "limited",
])
def test_boundaries(tmp_path, monkeypatch, case):
    from app.studio.provision import model

    monkeypatch.setattr(model, "_root", lambda: tmp_path / "no-model")
    key, repo, spec, paths = project(tmp_path, timeout=3 if case == "limited" else None)
    if case == "swapped":
        (repo / paths[2]).write_bytes(bytes([2, 3]))
        (repo / paths[3]).write_bytes(bytes([0, 1]))
    if case == "missing":
        (repo / paths[4]).unlink()
    if case == "unproven":
        script(repo, "DATA.md", "CC0. Daily orders.")
    use_agent = case in {"agent", "mixed_agent", "slow", "limited"}
    if case in {"slow", "limited"}:
        entry = repo / "study/main.py"
        script(repo / "study", "main.py", "import time\ntime.sleep(21)\n" + entry.read_text())
        assert (spec.timeout_seconds > 21) == (case == "slow")
    if case.startswith("mixed"):
        loader = repo / "study/loader.py"
        script(repo / "study", "loader.py", loader.read_text().replace(
            "(root / 'adjust.bin').read_bytes()", "open(root / 'adjust.bin', 'rb').read()"
        ))
        assert input_tools.replay(repo, spec).unknown
    if case == "opaque":
        script(
            repo / "study",
            "loader.py",
            """
def read_group(root, mode):
    def load(name):
        with open(root / name, 'rb') as stream:
            return list(stream.read())
    values = load('block-8.bin') + load('block-1.bin')
    return values, load('train.idx'), load('test.idx'), load('adjust.bin')[0]
""",
        )
        assert input_tools.replay(repo, spec).unknown
    subprocess.run(["docker", "tag", "python:3.12-slim", spec.image_tag], check=True)
    setup = SimpleNamespace(
        view=lambda **kw: dict(
            system=dict(ready=True), model=dict(ready=use_agent)
        ),
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    jobs = Jobs(tmp_path / "artifacts/studio")
    job = jobs.jobs[key]

    def reply(handler, prompt, n):
        context = json.loads(prompt[prompt.index('{"entry"') :])
        discovered = context["observed_paths"]
        if case in {"mixed_agent", "slow"}:
            return {"action": "propose", "paths": paths}
        if not context["feedback"]:
            return {"action": "propose", "paths": discovered[:-1]}
        if "read_mismatch" in prompt and len(context["feedback"]) == 1:
            return {
                "action": "check",
                "source": "import os\nprint(len(os.listdir('..')))",
            }
        assert context["feedback"][-1]["status"] == "success"
        return {"action": "propose", "paths": context["feedback"][0]["observed"]}

    with endpoint(monkeypatch, reply) as (calls, item):
        job.update(
            investigation={
                "calls": 0 if use_agent else 6,
                "paused": not use_agent,
            },
            consent=item.revision if use_agent else None,
        )
        jobs.resume(
            job, job.state["version"], lambda j: papers.resume(j, tmp_path, setup)
        )
        assert job.current.done.wait(10)
        assert not calls and not (job.workspace / "reproduction").exists()
        jobs.resume(
            job,
            job.state["version"],
            lambda j: papers.resume(j, tmp_path, setup),
            start_experiment=True,
        )
        assert job.current.done.wait(75 if case == "slow" else 45)
        print(
            case,
            job.state["status"],
            job.state["error"],
            job.state.get("paused_reason"),
        )
        assert job.state["status"] == "finished"
        if case == "limited":
            assert not job.state.get("result") and not calls
            assert "3 秒" in job.state["paused_reason"]
            assert len(list((job.workspace / "reproduction/runs").glob("*/run.json"))) == 1
        elif case == "slow":
            assert job.state.get("result"), job.state.get("paused_reason")
            assert job.state["result"]["observations"][0]["value"] == 12
            assert not calls
        elif case == "agent":
            assert (
                len(calls) == 3
                and job.state["result"]["verdict"]["status"] == "reproduced"
            )
        elif case in {"unproven", "opaque", "mixed", "mixed_agent"}:
            assert job.state.get("result"), job.state.get("paused_reason")
            assert not job.state["result"]["verdict"]
            assert job.state["result"]["observations"][0]["value"] == 12
            if use_agent:
                assert len(calls) <= 1
            else:
                assert job.state["investigation"]["calls"] == 6 and not calls
            if case.startswith("mixed"):
                assert job.state["investigation"]["observed"]["paths"] == paths[:-1]
            assert job.state["execution"]["data_check"]["usage"] == "unproven"
            if case == "opaque":
                assert job.state["execution"]["data_check"]["observation"]["trial"]["measurements"][0]["value"] == 12
        else:
            assert not job.state.get("result") and job.state["paused_reason"]
            if case == "swapped":
                assert job.state["investigation"]["observed"]["values"]["score"] == 12
                assert job.state["execution"]["data_check"]["usage"] == "mismatch"
            assert not calls


@pytest.mark.skipif(not os.getenv("STUDIO_R4"), reason="isolated Docker")
@pytest.mark.parametrize("monitored", [False, True, "startup_error"])
def test_runtime_repair(tmp_path, monkeypatch, monitored):
    key, folder = task(tmp_path)
    repo = folder / "repositories/synthetic-regression"
    script(
        repo,
        "experiments/forecast/train.py",
        "from component import measure as run\nrun()\nprint(open('../../observations/train.csv').read())",
    )
    script(
        repo,
        "experiments/forecast/component.py",
        "def evaluate():\n    print('test slope = 3')",
    )
    if monitored:
        script(
            repo,
            "experiments/forecast/train.py",
            "from component import measure as run\nrun()\n"
            "from pathlib import Path\n"
            "path = next(Path('../../observations').glob('train*.csv'))\n"
            "print(path.read_bytes())",
        )
    if monitored is True:
        monkeypatch.setattr(input_observer, "probe", lambda *args: {
            "paths": [], "incomplete": True,
            "trial": {"status": "timeout", "limit": 20, "measurements": []},
        })
    spec = json.loads((folder / "workspace/planning/spec.json").read_bytes())
    subprocess.run(["docker", "tag", "python:3.12-slim", spec["image_tag"]], check=True)
    setup = SimpleNamespace(
        view=lambda **kw: dict(system=dict(ready=True), model=dict(ready=True)),
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    jobs = Jobs(tmp_path / "artifacts/studio")
    job = jobs.jobs[key]

    def reply(handler, prompt, n):
        context = json.loads(prompt[prompt.index('{"error"') :])
        assert context["entry"] == ["python", "train.py"]
        if "checked" not in context:
            assert "ImportError" in context["error"]
            return {
                "action": "inspect",
                "queries": [
                    {"tool": "read_excerpt", "id": name}
                    for name in context["files"]
                    if name.endswith(("forecast/train.py", "forecast/component.py"))
                ],
            }
        if "trial" not in context:
            return {
                "action": "check",
                "source": "from pathlib import Path\nimport ast\nprint([f.name for f in ast.parse(Path('component.py').read_text()).body])",
            }
        assert context["trial"]["status"] == "success"
        name = context["trial"]["output"].strip("[]'\n")
        old = next(
            x["text"].splitlines()[0]
            for x in context["checked"]
            if x["text"].startswith("from ")
        )
        return {
            "action": "edit",
            "id": next(
                x["id"] for x in context["checked"] if x["text"].startswith("from ")
            ),
            "old": old,
            "new": old.replace("measure", name),
        }

    with endpoint(monkeypatch, reply) as (calls, item):
        job.update(consent=item.revision)
        jobs.resume(
            job,
            job.state["version"],
            lambda j: papers.resume(j, tmp_path, setup),
            start_experiment=True,
        )
        assert job.current.done.wait(60)
        print(job.state.get("error"), job.state.get("paused_reason"), len(calls))
        assert (
            len(calls) == 3
            and job.state["result"]["experiment_run"]["status"] == "success"
        )
        assert "measure" in (repo / "experiments/forecast/train.py").read_text()
        if monitored:
            assert job.state["execution"]["data_check"]["usage"] == "unproven"


@pytest.mark.skipif(not os.getenv("STUDIO_R4"), reason="isolated browser")
def test_browser(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from test_studio_resume import _serve
    from app.studio.provision import model

    monkeypatch.setattr(model, "_root", lambda: tmp_path / "no-model")
    with _serve(tmp_path / "web") as (http, jobs), sync_playwright() as browser:
        job = jobs.start(
            "pdf",
            "独立核对",
            lambda j: j.ask(
                "使用 AI 服务",
                "将向测试服务发送论文片段，可能收费。可随时停止。",
                ["send", "finish"],
                kind="consent",
                checkpoint="execution",
            ),
        )
        _at(job, "waiting")
        chrome = browser.chromium.launch(channel="chrome")
        page = chrome.new_page()
        page.set_default_timeout(5000)
        page.goto(str(http.base_url) + "#/job/" + job.directory.name)
        page.get_by_text("使用 AI 继续", exact=True).wait_for()
        for width in (1360, 390):
            page.set_viewport_size({"width": width, "height": 850})
            page.screenshot(path=tmp_path / f"consent-{width}.png")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.get_by_text("保存进度", exact=True).first.click()
        _at(job, "finished")
        job.update(
            paused_reason="本次调查已用完 6 次请求，仍未确认输入。计划和环境已保存。",
            can_continue=False,
        )
        page.reload()
        page.get_by_text("调查次数已用完", exact=True).wait_for()
        assert "数据核对" in page.locator(".pipeline").inner_text()
        assert not page.locator('[data-click="continue-experiment"]').count()
        for width in (1360, 390):
            page.set_viewport_size({"width": width, "height": 850})
            page.screenshot(path=tmp_path / f"pause-{width}.png")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        print(tmp_path)
        chrome.close()

@pytest.mark.skipif(not os.getenv("STUDIO_R4"), reason="isolated browser and Docker")
@pytest.mark.parametrize("waiting",[True,False])
def test_copy_and_continue(tmp_path,monkeypatch,waiting):
    from playwright.sync_api import sync_playwright
    from test_studio_resume import _serve
    from test_studio_restore import fingerprints
    from app.studio import restore, server
    from app.studio.provision import model
    monkeypatch.setattr(model,"_root",lambda:tmp_path/"no-model")
    source=tmp_path/"old"
    key,repo,spec,_=project(source)
    state_path=repo.parents[1]/"state.json"
    state=json.loads(state_path.read_bytes())
    state.update(investigation={"calls":6,"paused":True,"tools":5,"candidates":1})
    if waiting:
        state.update(status="waiting",prompt={"id":"old","actions":["recheck","finish"]})
    save_json(state_path,state)
    original=fingerprints(source)
    subprocess.run(["docker","tag","python:3.12-slim",spec.image_tag],check=True)
    monkeypatch.setattr(restore,"choose_folder",lambda:source)
    monkeypatch.setattr(server,"Setup",lambda _:SimpleNamespace(view=lambda **kw:dict(system=dict(ready=True),model=dict(ready=False)),engine=SimpleNamespace(docker_bin=lambda:None)))
    with _serve(tmp_path/"new") as (http,jobs), sync_playwright() as engine:
        ticket=http.post("/api/restore/choose",json={}).json()["rows"][0]["ticket"]
        assert http.post("/api/restore/apply",json={"ticket":ticket}).json()["copied"]
        job=jobs.jobs[key]
        assert not (job.workspace/"reproduction").exists()
        chrome=engine.chromium.launch(channel="chrome")
        page=chrome.new_page(viewport={"width":390 if waiting else 1360,"height":900})
        page.goto(str(http.base_url)+"#/job/"+key)
        page.get_by_text("继续复现",exact=True).click(timeout=7000)
        page.get_by_text("达到论文目标",exact=True).wait_for(timeout=30000)
        assert job.state["investigation"]["calls"]==6
        assert not job.state.get("model_calls")
        assert "本地实测" in page.locator("body").inner_text()
        assert "模块未接入" not in page.locator("body").inner_text()
        assert {s["stage"]:s["status"] for s in job.state["result"]["stages"]}["evaluation"] == "completed"
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.screenshot(path=tmp_path/"result.png",full_page=True)
        print(tmp_path)
        chrome.close()
    assert fingerprints(source)==original
