import json
from types import SimpleNamespace

import pytest

from app.reproduction.models import RunRequest
from app.studio import experiments, input_investigation


class Session:
    def __init__(self, root):
        self.workspace = root
        self.state = {
            "consent": "local",
            "plan": {"experiment_name": "Forecast", "dataset": "Cloud"},
        }
        self.current = SimpleNamespace(started=True)

    def check(self):
        pass

    def log(self, stage, message, **changes):
        self.state.update(changes)


class Model:
    _runner = SimpleNamespace(revision="local")

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def run_agent_turn(self, prompt, workspace, session):
        self.calls.append(prompt)
        return json.dumps(self.answer(prompt, len(self.calls)))


@pytest.mark.parametrize("documented", [True, False])
def test_unranked_entry(tmp_path, documented):
    script = "twilight.py"
    (tmp_path / script).write_text("print('test MAE = 3')")
    (tmp_path / "README.md").write_text("Forecast: use twilight.py with --evening")
    command = "python twilight.py --evening"
    inspection = SimpleNamespace(
        run_commands=[command] if documented else [], entry_points=[]
    )
    spec = SimpleNamespace(
        experiment_command=None, command_candidates=[], experiment_subdir="."
    )

    def respond(prompt, n):
        if documented:
            assert command in prompt
            return {"action": "select", "index": 0}
        if n == 1:
            return {
                "action": "inspect",
                "queries": [{"tool": "read_excerpt", "id": "README.md"}],
            }
        assert "Forecast: use" in prompt
        return {"action": "launch", "command": command}

    experiments.choose_command(
        Session(tmp_path),
        spec,
        agent=Model(respond),
        repo=tmp_path,
        inspection=inspection,
    )
    assert spec.experiment_command == command.split()


def test_copy_repair_can_fix_obsolete_method(tmp_path):
    path = tmp_path / "twilight.py"
    original = "point = series.as_matrix()\n"
    path.write_text(original)
    model = Model(
        lambda prompt, n: {
            "action": "edit",
            "id": path.name,
            "old": "series.as_matrix()",
            "new": "series.to_numpy()",
        }
    )
    request = RunRequest(
        command=["python", path.name], image_tag="local-test", workdir="/workspace"
    )
    revised = input_investigation.repair_run(
        Session(tmp_path),
        model,
        SimpleNamespace(repository=tmp_path),
        request,
        SimpleNamespace(error_summary="Missing method as_matrix"),
    )
    assert revised and revised.writable_copy and revised.patches
    assert path.read_text() == original


@pytest.mark.parametrize("fault", ["none", "absent", "wrong_digest"])
def test_dataset_bundle(monkeypatch, fault):
    import hashlib

    from app.studio import public_search

    source = {
        "id": 87,
        "metadata": {
            "title": "Cloud",
            "version": "1",
            "access_right": "open",
            "license": {"id": "cc-by-4.0"},
            "doi": "10.1234/example",
        },
        "files": [],
    }
    review = SimpleNamespace(
        name="Cloud",
        missing=["files/x.bin", "files/y.idx"],
        reads=SimpleNamespace(versions={"1"}, documented=["10.1234/example"]),
        hashes={},
    )
    for filename in ("x.bin", "y.idx"):
        source["files"].append(
            {
                "key": filename,
                "size": 5,
                "checksum": "md5:"
                + hashlib.md5(filename.encode(), usedforsecurity=False).hexdigest(),
            }
        )
    if fault == "absent":
        source["files"].pop()
    if fault == "wrong_digest":
        source["files"][-1]["checksum"] = "md5:0000"
    monkeypatch.setattr(public_search, "search", lambda name: [("Zenodo", [source])])
    monkeypatch.setattr(
        public_search, "download", lambda url, limit: url.split("/")[-2].encode()
    )
    if fault == "none":
        result, _ = public_search.bundle(review)
        assert result == {"files/x.bin": b"x.bin", "files/y.idx": b"y.idx"}
    else:
        with pytest.raises(public_search.Unavailable):
            public_search.bundle(review)


def test_launch_to_multifile_run(tmp_path, monkeypatch):
    import hashlib
    import os
    import subprocess

    if not os.getenv("STUDIO_R4"):
        pytest.skip("requires Docker")
    from test_studio_round2 import script, task
    from test_studio_round3 import endpoint

    from app.studio import jobs, papers, public_search, team
    from app.studio.provision import model

    monkeypatch.setattr(model, "_root", lambda: tmp_path / "offline")
    key, folder = task(tmp_path)
    repo = folder / "repositories/synthetic-regression"
    script(
        repo,
        "twilight.py",
        "print('test slope =', int(open('samples/a.csv').read()) + int(open('samples/b.csv').read()))",
    )
    script(repo, "README.md", "The forecast command is python twilight.py --evening")
    workspace = folder / "workspace"
    spec = team.ExperimentSpec.model_validate_json(
        (workspace / "planning/spec.json").read_bytes()
    )
    spec.experiment_command = None
    spec.experiment_subdir = "."
    job = jobs.Jobs(tmp_path / "artifacts/studio")
    record = job.jobs[key]
    commands = SimpleNamespace(run_commands=[], entry_points=[])
    pub = {
        "id": 99,
        "metadata": {
            "title": "Forecast",
            "doi": "10.1234/x",
            "version": "1",
            "access_right": "open",
            "license": {"id": "cc-zero"},
        },
        "files": [],
    }
    contents = {"first.csv": b"2", "second.csv": b"3"}
    for name, value in contents.items():
        pub["files"].append(
            {
                "key": name,
                "size": 1,
                "checksum": "md5:"
                + hashlib.md5(value, usedforsecurity=False).hexdigest(),
            }
        )
    monkeypatch.setattr(public_search, "search", lambda name: [("Zenodo", [pub])])
    monkeypatch.setattr(
        public_search, "download", lambda url, limit: contents[url.split("/")[-2]]
    )
    setup = SimpleNamespace(
        view=lambda **kw: {"system": {"ready": True}, "model": {"ready": True}},
        engine=SimpleNamespace(docker_bin=lambda: None),
    )
    subprocess.run(["docker", "tag", "python:3.12-slim", spec.image_tag], check=True)

    def reply(_, prompt, n):
        if "first.csv" in prompt:
            return {"a.csv": "first.csv", "b.csv": "second.csv"}
        if "The forecast command" in prompt:
            return {"action": "launch", "command": "python twilight.py --evening"}
        return {
            "action": "inspect",
            "queries": [{"tool": "read_excerpt", "id": "README.md"}],
        }

    with endpoint(monkeypatch, reply) as (calls, service):
        record.update(consent=service.revision)

        def start(j):
            agent = team.cli.PaperAnalysisAgent(
                job_root=j.directory.parent, **model.agent_kwargs()
            )
            experiments.choose_command(
                j, spec, agent=agent, repo=repo, inspection=commands
            )
            path = workspace / "planning/spec.json"
            jobs.save_json(path, spec.model_dump(mode="json"))
            j.update(spec_digest=hashlib.sha256(path.read_bytes()).hexdigest())
            papers.resume(j, tmp_path, setup)

        job.resume(record, record.state["version"], start, start_experiment=True)
        assert record.current.done.wait(40)
        assert record.state.get("result"), (
            record.state.get("error"),
            record.state.get("paused_reason"),
            len(calls),
        )
        assert record.state["result"]["observations"][0]["value"] == 5
        assert not record.state["result"]["verdict"]
        assert not (repo / "samples").exists()
