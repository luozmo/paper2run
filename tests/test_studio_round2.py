"""Independent execution checkpoints, no model account or user task."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from tempfile import mkdtemp

import pytest

from app.reproduction import ExperimentSpec, ReproductionPlan
from app.studio import data_inputs, restore, team, reader, catalog
from app.studio.jobs import save_json
from test_studio_resume import ClientJob, _serve, fake_resume  # noqa: F401
from test_studio_team import mock_team  # noqa: F401
from test_studio_restore import fingerprints
from test_studio_review_smoke import generated_task
from test_studio_input_scan import script


def task(base, public=False):
    key, _ = generated_task(base)
    folder = base / "artifacts/studio" / key
    planning = folder / "workspace/planning"
    repo = folder / "repositories/synthetic-regression"
    raw = json.loads((folder / "state.json").read_bytes())
    plan = raw["plan"]
    plan.update(
        dataset="Iris" if public else "Temperature readings",
        dataset_plan={"mode": "local"},
    )
    plan = ReproductionPlan.model_validate(plan).model_dump(mode="json")
    save_json(planning / "reproduction_plan.json", plan)
    if public:
        script(
            repo,
            "train.py",
            """
import csv,hashlib
from pathlib import Path
path=Path("observations/flowers.csv")
with open(path) as f:
    samples=list(csv.DictReader(f))
print("read",len(samples),len(set(row["class"] for row in samples)),hashlib.sha256(path.read_bytes()).hexdigest())
print("test slope = 3")
""",
        )
        script(
            repo,
            "DATA.md",
            "IRIS dataset. 150 samples. sepal length, sepal width, petal length, petal width, class. Full dataset for evaluation.",
        )
    else:
        script(
            repo,
            "experiments/forecast/train.py",
            """
from loader import forecast
forecast()
""",
        )
        script(
            repo,
            "experiments/forecast/loader.py",
            """
import hashlib,json
from pathlib import Path
def forecast():
    root=Path("../../observations")
    values=[]
    for split in ("train","test"):
        with open(root / f"{split}.csv") as f:
            values.append(int(f.read()))
    offset=json.loads((root/"stations.json").read_text())["offset"]
    factor=int((root/"features.txt").read_text())
    print("read",*values,offset,factor)
    print("test slope =", sum(values)*factor+offset)
""",
        )
        for file, value in {
            "train.csv": "3",
            "test.csv": "7",
            "stations.json": '{"offset":5}',
            "features.txt": "2",
        }.items():
            script(repo, "observations/" + file, value)
            script(repo, "other/" + file, "99")
        script(repo, "other/run.py", "open('train.csv')")
    spec = ExperimentSpec.model_validate(
        dict(
            experiment_name=plan["experiment_name"],
            image_tag=team.cli._build_image_tag(key),
            workdir="/work",
            dataset_request={
                "name": plan["dataset"],
                "target_relative_path": "dataset/placeholder",
            },
            smoke_commands=["python --version"],
            experiment_command=["python", "train.py"],
            metric_targets=[plan["metric"]],
            mounts=[
                {"host_path": str(repo), "container_path": "/work", "read_only": True}
            ],
        )
    )
    doc = spec.model_dump(mode="json")
    if "experiment_subdir" in doc and not public:
        doc["experiment_subdir"] = "experiments/forecast"
    elif not public:
        doc["experiment_command"] = ["python", "experiments/forecast/train.py"]
    save_json(planning / "spec.json", doc)
    raw.update(
        status="waiting",
        checkpoint="execution",
        stage="实验执行",
        error="",
        plan=plan,
        prompt={"id": "old", "text": "旧确认", "actions": ["run", "finish"]},
        execution={"dataset": doc["dataset_request"]},
        spec_digest=hashlib.sha256((planning / "spec.json").read_bytes()).hexdigest(),
    )
    save_json(folder / "state.json", raw)
    return key, folder


@pytest.mark.parametrize("mode", ["waiting", "saved", "changed"])
def test_execution_copy(tmp_path, request, monkeypatch, mode):
    if not hasattr(team.cli, "DockerSandboxRunner"):
        pytest.skip("integrated runner")
    data = request.getfixturevalue("fake_resume")
    data.ready["model"]["ready"] = False
    source = tmp_path / "prior"
    key, folder = task(source)
    if mode == "saved":
        state = json.loads((folder / "state.json").read_bytes())
        save_json(folder / "state.json", dict(state, status="finished", prompt=None))
    old = fingerprints(source)
    monkeypatch.setattr(restore, "choose_folder", lambda: source)
    with _serve(tmp_path / "new") as (http, jobs):
        ticket = http.post("/api/restore/choose", json={}).json()["rows"][0]["ticket"]
        assert http.post("/api/restore/apply", json={"ticket": ticket}).json()["copied"]
        session = ClientJob(http, jobs, key, [])
        session.resume(session.state("finished"))
        waiting = session.state("waiting")
        assert waiting["execution"]["data_check"]["count"] == 4
        assert "run" in waiting["prompt"]["actions"]
        assert "placeholder" not in json.dumps(waiting)
        session.press("recheck")
        current = session.state("waiting")
        assert current["prompt"]["id"] != waiting["prompt"]["id"]
        assert (
            http.post(
                session.url + "/decide",
                json={"prompt": waiting["prompt"]["id"], "action": "run"},
            ).status_code
            == 409
        )
        if mode == "changed":
            (
                session.job.directory
                / "repositories/synthetic-regression/observations/train.csv"
            ).write_text("8")
            session.press("run")
            assert session.state("waiting")["prompt"]["id"] != current["prompt"]["id"]
            assert not data.commands
        session.press("run")
        session.state("finished")
        assert len(data.commands) == 2 and not data.turns and not data.builds
        assert (
            json.loads(
                (session.job.workspace / "planning/effective-spec.json").read_bytes()
            )["dataset_request"]
            is None
        )
    assert old == fingerprints(source)


@pytest.mark.skipif(
    not os.getenv("STUDIO_R2_REAL"),
    reason="explicit independent Docker and public data test",
)
@pytest.mark.parametrize("public", [False, True])
def test_real_read(tmp_path, public, monkeypatch):
    from app.studio.provision import model
    from app.studio import papers

    monkeypatch.setattr(model, "_root", lambda: tmp_path / "no-model")
    base = Path(mkdtemp(dir=os.environ["STUDIO_R2_REAL"], prefix="data-"))
    key, folder = task(base, public)
    from app.studio.jobs import Job

    state = json.loads((folder / "state.json").read_bytes())
    state.update(status="running", prompt=None)
    job = Job(folder, state)
    tag = team.cli._build_image_tag(key)
    subprocess.run(["docker", "tag", "python:3.12-slim", tag], check=True)
    from types import SimpleNamespace

    setup = SimpleNamespace(
        view=lambda **kw: {"system": {"ready": True}, "model": {"ready": False}},
        engine=SimpleNamespace(docker_bin=lambda: None),
    )

    def execute():
        job.run(lambda j: papers.resume(j, base, setup))

    import threading, time

    worker = threading.Thread(target=execute, daemon=True)
    worker.start()
    for _ in range(1200):
        if job.state["status"] != "running":
            break
        time.sleep(0.1)
    print(base, job.state.get("error"), job.state.get("execution"), flush=True)
    assert job.state["status"] == "waiting"
    assert "run" in job.state["prompt"]["actions"]
    job.decide({"prompt": job.state["prompt"]["id"], "action": "run"})
    worker.join(95)
    assert not worker.is_alive()
    output = json.loads((job.workspace / "reproduction/result.json").read_bytes())
    run = output["experiment_run"]
    assert run["status"] == "success", run
    log = Path(run["stdout_path"]).read_text()
    print(log, flush=True)
    if public:
        assert "read 150 3 " in log
        assert (
            json.loads((job.workspace / "planning/input-review.json").read_bytes())[
                "inputs"
            ]["observations/flowers.csv"]
            in log
        )
    else:
        assert "read 3 7 5 2" in log and "test slope = 25" in log
    assert not (
        folder / "repositories/synthetic-regression/observations/flowers.csv"
    ).exists()


def test_reader_rejects_generic_and_internal_text():
    from test_studio_team import _plan

    plan = ReproductionPlan.model_validate(_plan())
    result = reader.descriptions(
        plan,
        {
            "A": {
                "task": "根据输入预测类别，与真实标签比较",
                "meaning": "每 100 条成功 80 条",
            },
            "B": {
                "task": "根据影评用词判断观众是否喜欢这部电影",
                "difference": "python train.py --secret",
            },
        },
    )
    assert "task" not in result["A"] and "meaning" not in result["A"]
    assert "影评" in result["B"]["task"] and "difference" not in result["B"]


@pytest.mark.parametrize(
    "scenario", ["version", "restricted", "split", "bad_checksum", "timeout", "cache"]
)
def test_catalog(tmp_path, monkeypatch, scenario):
    name = "Example"
    doc = {
        "name": name,
        "uci_id": 5,
        "last_updated": "2023",
        "dataset_doi": "10.24432/Test",
        "repository_url": catalog.ORIGIN + "/dataset/5/example",
        "data_url": catalog.ORIGIN + "/static/public/5/data.csv",
        "variables": [{"name": "size"}, {"name": "class"}],
        "target_col": ["class"],
        "num_instances": 2,
    }
    content = b"size,class\n1,a\n2,b\n"
    calls = []

    def fetch(route, limit):
        calls.append(route)
        if route.endswith("list"):
            return json.dumps({"data": [{"name": name, "id": 5}]}).encode()
        if route.startswith("/api/"):
            return json.dumps({"data": doc}).encode()
        if route.startswith("/dataset/"):
            if scenario == "restricted":
                return b"<h2>License</h2><div>request access</div>"
            return b"<h2>License</h2><div>https://creativecommons.org/licenses/by/4.0/</div>"
        if scenario == "timeout":
            raise catalog.httpx.ReadTimeout("offline")
        return content

    monkeypatch.setattr(catalog, "fetch", fetch)
    review = data_inputs.Review("missing", "", name=name, missing=["data.csv"])
    review.reads.expected_columns["data.csv"] = ["class"]
    if scenario == "version":
        review.reads.versions = {"1.0"}
    if scenario == "split":
        review.reads.explicit_splits = {"test"}
    if scenario == "cache":
        first = catalog.obtain(review, tmp_path, None)
        calls.clear()
        assert catalog.obtain(review, tmp_path, None) == first and not calls
    else:
        with pytest.raises(catalog.Unavailable):
            catalog.obtain(
                review, tmp_path, "0" * 64 if scenario == "bad_checksum" else None
            )
        assert not (tmp_path / "verified").exists()
        if scenario in {"version", "restricted", "split"}:
            assert not any(r.endswith("csv") for r in calls)


def test_generated_requires_read(tmp_path):
    from test_studio_team import _plan

    plan = ReproductionPlan.model_validate(_plan())
    plan = plan.model_copy(update={"dataset_plan": None, "dataset": "demo"})
    spec = ExperimentSpec(
        experiment_name="test",
        image_tag="test",
        experiment_command=["python", "run.py"],
    )
    script(tmp_path, "run.py", "open('result.txt','w')")
    assert not data_inputs.review(tmp_path, tmp_path, plan, spec).ready
    script(tmp_path, "run.py", "open('generated.csv','w')\nopen('generated.csv')")
    assert data_inputs.review(tmp_path, tmp_path, plan, spec).kind == "generated"
    script(
        tmp_path,
        "run.py",
        "open('missing.csv')\nopen('generated.csv','w')\nopen('generated.csv')",
    )
    assert not data_inputs.review(tmp_path, tmp_path, plan, spec).ready


def test_reject_ambiguous_archives():
    import zipfile, io

    for names in (["../a.csv"], ["A.csv", "a.csv"]):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            for name in names:
                z.writestr(name, "data")
        with pytest.raises(catalog.Unavailable):
            catalog.unpack(buffer.getvalue())


def test_reader_view_no_raw_material():
    from test_studio_team import _plan

    marker = "UniqueMarker123"
    plan = _plan()
    plan["selection_reason"] = marker
    plan["metric"]["evidence"][0]["quote"] = marker
    state = {
        "plan": plan,
        "dockerfile": marker,
        "events": [{"text": "python " + marker}],
        "execution": {"smoke": [marker], "command": [marker]},
    }
    assert marker not in json.dumps(reader.display(state))
