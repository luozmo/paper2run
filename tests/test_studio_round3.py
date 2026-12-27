"""Independent data investigation and cancellation, using only loopback model services."""

import hashlib
import json
import os
import struct
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.studio import papers, team, input_tools, data_inputs
from app.studio.jobs import Jobs, save_json
from app.studio.provision import model
from app.studio.provision.model_support import compat, service
from test_studio_round2 import task, script
from test_studio_resume import _serve, ClientJob, fake_resume  # noqa: F401
from test_studio_team import mock_team, _at, _reply  # noqa: F401


@contextmanager
def endpoint(monkeypatch, reply, protocol="responses", stream=False):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = (
                data["input"][0]["content"][0]["text"]
                if protocol == "responses"
                else data["messages"][1]["content"]
            )
            calls.append(prompt)
            result = reply(self, prompt, len(calls))
            if result is None:
                return
            text = json.dumps(result)
            obj = (
                {"output_text": text}
                if protocol == "responses"
                else {"choices": [{"message": {"content": text}}]}
            )
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(obj).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        item = service.Connection(
            "custom",
            f"http://127.0.0.1:{server.server_port}/v1",
            "fixture",
            protocol,
            stream,
            "isolated",
            b"",
        )
        monkeypatch.setattr(
            service.Connection, "open_key", lambda self: "fake-test-key"
        )
        monkeypatch.setattr(service, "checked", lambda rev: item)
        monkeypatch.setattr(model, "_connection", lambda: item)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield calls, item
        finally:
            server.shutdown()
            thread.join()


def meter(base):
    key, folder = task(base)
    repo = folder / "repositories/synthetic-regression"
    src = repo / "experiments/meter"
    script(
        src,
        "main.py",
        """
import argparse
from registry import sample
p=argparse.ArgumentParser()
p.add_argument('--line')
p.add_argument('--batch')
p.add_argument('--mode')
args=p.parse_args()
values,train,test,gain=sample(args.line,args.batch,args.mode)
pred=sum(values[i] for i in train)*gain/len(train)
error=sum(abs(values[i]*gain-pred) for i in test)/len(test)
print('calculation',train,test,gain,pred,error)
print('test slope =',pred)
""",
    )
    script(
        src,
        "registry.py",
        """
from reader import load_group
def sample(line,batch,mode):
    return load_group(line,batch,mode)
""",
    )
    script(
        src,
        "reader.py",
        """
from pathlib import Path
import json,struct,hashlib
from adjust import scale
def load_group(line,batch,mode):
    cfg=json.loads(Path('layout.json').read_text())
    root=Path('../../parts') / cfg['lines'][line] / batch
    values=[]
    for n in cfg['ids']:
        blob=(root / f'part-{n:02d}.bin').read_bytes()
        print('read',hashlib.sha256(blob).hexdigest())
        values.extend(struct.unpack('<BBhh',blob)[2:])
    train=(root/'train.idx').read_bytes()
    test=(root/'test.idx').read_bytes()
    print('read',hashlib.sha256(train).hexdigest())
    print('read',hashlib.sha256(test).hexdigest())
    gain=scale(root,mode)
    return values,list(train[1:]),list(test[1:]),gain
""",
    )
    script(
        src,
        "adjust.py",
        """
import hashlib
def scale(root,mode):
    if mode=='calibrated':
        data=(root/'gain.bin').read_bytes()
        print('read',hashlib.sha256(data).hexdigest())
        return data[1]
    return 1
""",
    )
    script(
        src,
        "layout.json",
        json.dumps({"lines": {"east": "river", "west": "hill"}, "ids": [2, 5, 11]}),
    )
    files = [
        "part-02.bin",
        "part-05.bin",
        "part-11.bin",
        "train.idx",
        "test.idx",
        "gain.bin",
    ]
    for group, code in [("river", 2), ("hill", 3)]:
        root = repo / "parts" / group / "7"
        root.mkdir(parents=True)
        for i, n in enumerate([2, 5, 11]):
            a = 1 + i * 4 if code == 2 else 101 + i * 4
            (root / files[i]).write_bytes(struct.pack("<BBhh", code, n, a, a + 2))
        (root / "train.idx").write_bytes(bytes([code, 0, 2, 4]))
        (root / "test.idx").write_bytes(bytes([code, 1, 3, 5]))
        (root / "gain.bin").write_bytes(bytes([code, code]))
    path = folder / "workspace/planning/spec.json"
    spec = json.loads(path.read_bytes())
    spec.update(
        experiment_command=[
            "python",
            "main.py",
            "--line",
            "east",
            "--batch",
            "7",
            "--mode",
            "calibrated",
        ],
        experiment_subdir="experiments/meter",
    )
    save_json(path, spec)
    state = json.loads((folder / "state.json").read_bytes())
    state.update(
        spec_digest=hashlib.sha256(path.read_bytes()).hexdigest(),
        status="finished",
        prompt=None,
    )
    save_json(folder / "state.json", state)
    return key, repo, ["parts/river/7/" + n for n in files]


@pytest.mark.parametrize("protocol,forced", [("chat", False), ("responses", True)])
@pytest.mark.skipif(not os.getenv("STUDIO_R3"), reason="independent Docker run")
def test_investigate(tmp_path, monkeypatch, protocol, forced):
    key, repo, paths = meter(tmp_path)
    if forced:
        (repo / paths[-1]).write_bytes(bytes([2, 3]))
    tag = team.cli._build_image_tag(key)
    subprocess.run(["docker", "tag", "python:3.12-slim", tag], check=True)
    if forced:
        original = data_inputs.inspect_inputs

        def unknown(*args, **kw):
            reads = original(*args, **kw)
            reads.unknown = True
            reads.unresolved.add("reader.py:9")
            return reads

        monkeypatch.setattr(data_inputs, "inspect_inputs", unknown)

    def reply(handler, prompt, n):
        pytest.fail("local replay is sufficient")

    setup = SimpleNamespace(
        view=lambda **kw: {"system": {"ready": True}, "model": {"ready": True}},
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    with endpoint(monkeypatch, reply, protocol) as (calls, item):
        jobs = Jobs(tmp_path / "artifacts/studio")
        job = jobs.jobs[key]
        jobs.resume(
            job, job.state["version"], lambda j: papers.resume(j, tmp_path, setup)
        )
        _at(job, "waiting")
        assert not calls
        assert not calls
        assert job.state["execution"]["data_check"]["count"] == 6
        assert not (job.workspace / "reproduction/result.json").exists()
        _reply(job, "run")
        job.current.done.wait(60)
        assert job.state["status"] == "finished", job.state["error"]
        output = json.loads((job.workspace / "reproduction/result.json").read_bytes())
        run = output["experiment_run"]
        assert run["status"] == "success", run
        text = Path(run["stdout_path"]).read_text()
        print(protocol, forced, text)
        assert [l.split()[1] for l in text.splitlines() if l.startswith("read ")] == [
            hashlib.sha256((repo / p).read_bytes()).hexdigest() for p in paths
        ]
        assert (
            "calculation [0, 2, 4] [1, 3, 5] "
            + ("3 15.0 10.0" if forced else "2 10.0 6.666666666666667")
            in text
        )
        observed = json.loads(
            (job.workspace / "planning/observed-reads.json").read_bytes()
        )
        assert list(observed["inputs"]) == paths
        assert observed["run_id"] == job.current.id
        assert job.state["execution"]["data_check"]["usage"] == "unproven"


@pytest.mark.skipif(not os.getenv("STUDIO_R3"), reason="isolated browser")
@pytest.mark.parametrize("protocol,stream", [("chat", False), ("responses", True)])
def test_stop_browser(tmp_path, monkeypatch, protocol, stream):
    from playwright.sync_api import sync_playwright

    entered = threading.Event()
    leave = threading.Event()

    def slow(handler, prompt, n):
        if stream:
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
            handler.wfile.write(
                b'data: {"type":"response.output_text.delta","delta":"a"}\n\n'
            )
            handler.wfile.flush()
        entered.set()
        leave.wait(15)

    monkeypatch.setattr(model, "_root", lambda: tmp_path / "empty")
    with (
        endpoint(monkeypatch, slow, protocol, stream) as (calls, item),
        _serve(tmp_path / "ui") as (http, jobs),
        sync_playwright() as engine,
    ):
        browser = engine.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 390, "height": 830})
        page.set_default_timeout(5000)
        try:
            for i in range(5):
                entered.clear()
                leave.clear()
                job = jobs.start(
                    "pdf",
                    "独立停止测试",
                    lambda j: compat.request(item, "DATA_INVESTIGATION"),
                )
                assert entered.wait(3)
                page.goto(str(http.base_url) + "#/job/" + job.directory.name)
                page.locator('[data-click="stop"]').click()
                page.evaluate("""() => {
                    window.times = {};
                    document.addEventListener('submit', () => window.times.start = performance.now(), {capture:true,once:true});
                    new MutationObserver(() => {
                        if (!window.times.feedback && document.body.innerText.includes('正在停止')) window.times.feedback = performance.now();
                    }).observe(document.body,{subtree:true,childList:true,characterData:true})
                }""")
                page.locator("dialog button[type=submit]").click()
                page.get_by_text("任务已停止", exact=True).wait_for()
                times = page.evaluate("window.times")
                first = jobs.start(
                    "pdf", "新任务", lambda j: j.log("开始", "已进入第一步")
                )
                _at(first, "finished")
                elapsed = page.evaluate("performance.now()-window.times.start")
                assert job.current.done.wait(3)
                print(
                    protocol,
                    i,
                    times["feedback"] - times["start"],
                    elapsed,
                    page.evaluate("performance.now()-window.times.start"),
                )
                assert times["feedback"] - times["start"] < 1000 and elapsed < 5000
                assert len(calls) == i + 1 and job.state["remote_pending"]
                assert job.stop(job.current.id)["status"] == "stopped"
                leave.set()
            page.screenshot(path=tmp_path / "stop.png")
        finally:
            leave.set()
            browser.close()


def test_refusal_and_recheck(tmp_path, monkeypatch):
    key, repo, paths = meter(tmp_path)
    (repo / paths[-1]).unlink()
    setup = SimpleNamespace(
        view=lambda **kw: {"system": {"ready": True}, "model": {"ready": True}},
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    with endpoint(monkeypatch, lambda *a: pytest.fail("no model request")) as (
        calls,
        item,
    ):
        jobs = Jobs(tmp_path / "artifacts/studio")
        job = jobs.jobs[key]
        jobs.resume(
            job, job.state["version"], lambda j: papers.resume(j, tmp_path, setup)
        )
        assert "run" not in _at(job, "waiting")["prompt"]["actions"]
        _reply(job, "finish")
        _at(job, "finished")
        assert not calls
        assert job.state["checkpoint"] == "execution"


def test_late_write_and_resume(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    jobs = Jobs(tmp_path)

    def worker(job):
        job.update(checkpoint="execution")
        entered.set()
        release.wait(5)
        save_json(job.workspace / "late.json", {"old": True})
        job.update(stage="old")

    job = jobs.start("pdf", "test", worker)
    assert entered.wait(2)
    old = job.current
    receipt = job.stop(old.id)
    assert receipt["status"] == "stopped"
    jobs.resume(job, receipt["version"], lambda j: j.log("恢复", "已恢复"))
    release.set()
    assert old.done.wait(2)
    assert job.current.done.wait(2)
    assert not (job.workspace / "late.json").exists()
    assert job.state["stage"] == "恢复"
    from app.studio.jobs import Conflict

    with pytest.raises(Conflict):
        job.stop(old.id)


def test_reject_wrong_group(tmp_path):
    key, repo, paths = meter(tmp_path)
    spec = team.ExperimentSpec.model_validate_json(
        (repo.parents[1] / "workspace/planning/spec.json").read_bytes()
    )
    reads = data_inputs.inspect_inputs(
        repo, spec.experiment_command, spec.experiment_subdir, spec.workdir
    )
    assert reads.unknown
    bad = paths[:-1] + [paths[-1].replace("river", "hill")]
    assert input_tools.verify(repo, spec, bad, reads)[1]["code"] == "group_mismatch"
    assert (
        input_tools.verify(repo, spec, paths[:-1], reads)[1]["code"] == "uncovered_read"
    )
    (repo / paths[-1]).unlink()
    assert input_tools.verify(repo, spec, paths, reads)[1]["code"] == "path_absent"


@pytest.mark.skipif(
    not os.getenv("STUDIO_R3_PUBLIC"), reason="public dataset and Docker"
)
def test_public_project(tmp_path, monkeypatch):
    key, folder = task(tmp_path, public=True)
    repo = folder / "repositories/synthetic-regression"
    planning = folder / "workspace/planning"
    plan = json.loads((planning / "reproduction_plan.json").read_bytes())
    plan["dataset"] = "palmerpenguins"
    save_json(planning / "reproduction_plan.json", plan)
    spec = json.loads((planning / "spec.json").read_bytes())
    spec["dataset_request"]["name"] = plan["dataset"]
    save_json(planning / "spec.json", spec)
    state = json.loads((folder / "state.json").read_bytes())
    state.update(
        plan=plan,
        spec_digest=hashlib.sha256((planning / "spec.json").read_bytes()).hexdigest(),
        status="finished",
        prompt=None,
    )
    save_json(folder / "state.json", state)
    script(repo, "DATA.md", "palmerpenguins v0.1.0 Horst Hill Gorman. Full dataset.")
    script(
        repo,
        "train.py",
        """
import csv,hashlib
from pathlib import Path
path=Path('penguins.csv')
with open(path) as f:
    data=list(csv.DictReader(f))
print('read',len(data),len(set(row['species'] for row in data)),hashlib.sha256(path.read_bytes()).hexdigest())
print('test slope =',len(data))
""",
    )
    original = data_inputs.inspect_inputs

    def columns(*args, **kw):
        reads = original(*args, **kw)
        reads.expected_columns["penguins.csv"] = ["species", "island"]
        return reads

    monkeypatch.setattr(data_inputs, "inspect_inputs", columns)
    monkeypatch.setattr(model, "_root", lambda: tmp_path / "no-model")
    subprocess.run(
        ["docker", "tag", "python:3.12-slim", team.cli._build_image_tag(key)],
        check=True,
    )
    setup = SimpleNamespace(
        view=lambda **kw: {"system": {"ready": True}, "model": {"ready": False}},
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    jobs = Jobs(tmp_path / "artifacts/studio")
    job = jobs.jobs[key]
    jobs.resume(job, job.state["version"], lambda j: papers.resume(j, tmp_path, setup))
    with job.gate:
        assert job.gate.wait_for(lambda: job.state["status"] != "running", 60)
    _reply(job, "search_public")
    with job.gate:
        assert job.gate.wait_for(lambda: job.state["status"] != "running", 60)
    print(job.state.get("execution", {}).get("data_check"), job.state["error"])
    assert job.state["status"] == "waiting"
    _reply(job, "run")
    assert job.current.done.wait(45)
    output = json.loads((job.workspace / "reproduction/result.json").read_bytes())
    run = output["experiment_run"]
    assert run["status"] == "success", run
    log = Path(run["stdout_path"]).read_text()
    print(log)
    assert "read 344 3" in log
    assert (
        json.loads((planning / "input-review.json").read_bytes())["inputs"][
            "penguins.csv"
        ]
        in log
    )


def test_stop_investigation(tmp_path, monkeypatch):
    from test_studio_round4 import project
    key, repo, spec, paths = project(tmp_path)
    monkeypatch.setattr(team, "_require_image", lambda *args:"local")
    monkeypatch.setattr("app.studio.input_observer.probe", lambda *args:None)
    entered = threading.Event()
    release = threading.Event()

    def reply(handler, prompt, n):
        entered.set()
        release.wait(10)
        return {"action": "propose", "paths": paths}

    setup = SimpleNamespace(
        view=lambda **kw: dict(system=dict(ready=True), model=dict(ready=True)),
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    with endpoint(monkeypatch, reply) as (calls, item):
        jobs = Jobs(tmp_path / "artifacts/studio")
        job = jobs.jobs[key]
        job.update(consent=item.revision)
        jobs.resume(
            job, job.state["version"], lambda j: papers.resume(j, tmp_path, setup), start_experiment=True
        )
        assert entered.wait(3)
        receipt = job.stop(job.current.id)
        assert job.current.done.wait(3)
        assert receipt["remote_pending"]
        release.set()
        jobs.resume(
            job, receipt["version"], lambda j: papers.resume(j, tmp_path, setup)
        )
        assert job.current.done.wait(5)
        assert not job.state["prompt"]
        _at(job, "finished")
        assert len(calls) == 1
        assert job.state["investigation"]["calls"] == 1
        assert not (job.workspace / "reproduction/result.json").exists()


def test_public_no_match(monkeypatch, tmp_path):
    from app.studio import public_search

    review = data_inputs.Review("missing", "", name="example", missing=["data.csv"])
    monkeypatch.setattr(
        public_search, "search", lambda name: iter([("Zenodo", []), ("GitHub", [])])
    )
    with pytest.raises(public_search.Unavailable, match="未找到匹配"):
        public_search.discover(review, tmp_path, None, uci_missing=True)
    monkeypatch.setattr(
        public_search, "search", lambda name: iter([("Zenodo", None), ("GitHub", [])])
    )
    with pytest.raises(public_search.Unavailable, match="暂不可用"):
        public_search.discover(review, tmp_path, None, uci_missing=True)
