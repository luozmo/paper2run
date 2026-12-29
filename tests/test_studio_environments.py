import json
import subprocess
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from app.reproduction import builder
from app.studio import environments as env, queueing, team


def earlier(**updates):
    return dict(dict(managed=True,revision="stable",runs=[{"value":80}],
                     image="sha256:verified", recipe={"cwd":"suite"},
                     spec={"image_tag":"paper2run-1234567812345678:latest",
                           "experiment_name":"other"}),**updates)


def test_environment_preview_uses_only_recorded_build_fields(tmp_path):
    batch = "a" * 32
    folder = tmp_path / "runs" / batch[:12] / "environment"
    folder.mkdir(parents=True)
    assert env.build_summary(tmp_path, batch) is None
    assert env.build_summary(tmp_path, "../invalid") is None
    tag = "paper2run-1234567812345678:latest"
    receipt = folder / "build_result.json"
    receipt.write_text(json.dumps(dict(image_tag=tag, status="success", duration_seconds=12.35,
                                       log_path="private.log")), encoding="utf8")
    assert env.build_summary(tmp_path, batch)["pins"] == []
    (folder / "Dockerfile").write_text(
        "FROM python:3.12-slim\nENV KEY=private\n"
        "RUN python -m pip install \\\n    --index-url https://example.org 'simple==2.0'\n",
        encoding="utf8",
    )
    assert env.build_summary(tmp_path, batch) == dict(
        tag=tag, base="python:3.12-slim", success=True, seconds=12.3, pins=["simple==2.0"]
    )
    receipt.write_text("{", encoding="utf8")
    assert env.build_summary(tmp_path, batch) is None


def test_candidates_skip_stale_and_unknown():
    parent=NS(state={"queue":{"rows":{"a":earlier(revision="old"),"b":earlier(runs=[]),
        "c":earlier(image="wrong"),"d":earlier(),"e":earlier()}}})
    result=env.candidates(parent,{"revision":"stable"},lambda t:"sha256:verified")
    assert len(result)==1 and result[0]["folder"]=="suite"
    assert not env.candidates(parent,{"revision":"unknown"},lambda t:"sha256:verified")
    assert not env.candidates(parent,{"revision":"stable"},lambda t:"deleted")


def test_other_experiment_reuses_verified_image_before_model(tmp_path, monkeypatch):
    agent=Mock()
    agent._runner.revision="accepted"
    child=NS(workspace=tmp_path, state={"consent":"accepted"},current=NS(started=True),log=Mock())
    child.update=child.state.update
    parent=NS(state={"queue":{"rows":{"a":earlier()}}})
    row={"id":"new","revision":"stable","batch":"a"*32}
    monkeypatch.setattr(team,"_docker_path",lambda setup:"docker")
    monkeypatch.setattr(team,"_require_image",lambda binary,tag:"sha256:verified")
    build=Mock()
    monkeypatch.setattr(team,"_prepare_image",build)
    spec=queueing._prepare(parent,child,NS(experiment_name="fresh",targets=[]),
          NS(repository_path=tmp_path),None,agent,row)
    build.assert_not_called()
    agent.plan_environment.assert_not_called()
    assert row["managed"] and row["image"]=="sha256:verified"
    assert spec.experiment_name=="fresh" and not spec.experiment_command
    assert spec.image_tag==earlier()["spec"]["image_tag"]


def test_retry_rebinds_only_verified_repo_after_copy(tmp_path, monkeypatch):
    current = tmp_path / "copied" / "repositories" / "repo"
    current.mkdir(parents=True)
    row = earlier(batch="a"*32)
    row["spec"]["mounts"] = [dict(host_path=str(tmp_path/"old"), container_path="/workspace", read_only=True)]
    child = NS(workspace=tmp_path,state={"consent":"accepted"},current=NS(started=True),log=Mock())
    child.update = child.state.update
    agent = NS(_runner=NS(revision="accepted"))
    monkeypatch.setattr(team, "_docker_path", lambda setup:"docker")
    monkeypatch.setattr(team, "_require_image", lambda binary,tag:row["image"])
    for _ in range(2):
        spec = queueing._prepare(NS(state={}),child,NS(experiment_name="copied", targets=[]),
                                 NS(repository_path=current),None,agent,row)
        assert "mounts" not in row["spec"]
        team._check_mount(spec,current)
        with pytest.raises(ValueError):
            team._check_mount(spec,tmp_path/"old")


def test_build_refused_before_model(monkeypatch):
    agent=Mock()
    monkeypatch.setattr(env,"build_guard",Mock(side_effect=env.EnvironmentBlocked("磁盘空间不足")))
    with pytest.raises(env.EnvironmentBlocked):
        queueing._new_environment(NS(workspace=None),None,None,None,agent,{})
    agent.plan_environment.assert_not_called()


def test_space_is_per_volume(tmp_path,monkeypatch):
    disk=tmp_path/"other"
    monkeypatch.setattr(env.shutil,"disk_usage",lambda p:NS(free=(6 if p==disk else 12)*env.GIB))
    env.inspect_space(tmp_path,[disk])
    with pytest.raises(env.EnvironmentBlocked,match="8 GB"):
        env.inspect_space(tmp_path,[disk],building=True)
    monkeypatch.setattr(env.shutil,"disk_usage",lambda p:NS(free=(12 if p==disk else 1)*env.GIB))
    with pytest.raises(env.EnvironmentBlocked,match="2 GB"):
        env.inspect_space(tmp_path,[disk],building=True)


def test_mid_build_low_space_kills_only_client(monkeypatch):
    process=Mock()
    process.wait.side_effect=subprocess.TimeoutExpired("docker",1)
    process.poll.return_value=None
    factory=Mock()
    factory.return_value.__enter__=Mock(return_value=process)
    factory.return_value.__exit__=Mock(return_value=False)
    monkeypatch.setattr(subprocess,"Popen",factory)
    token=builder.build_watch.set(Mock(side_effect=[None,env.EnvironmentBlocked("磁盘空间不足")]))
    try:
        with pytest.raises(env.EnvironmentBlocked):
            builder._execute_build(["docker","build"],timeout=10,check=False)
        process.kill.assert_called_once()
    finally:
        builder.build_watch.reset(token)


@pytest.mark.parametrize("message",["read-only file system","input/output error","no space left on device"])
def test_storage_failure_is_not_an_ai_repair(tmp_path,message):
    (tmp_path/"build.log").write_text(message)
    with pytest.raises(env.EnvironmentBlocked):
        env.check_failure(NS(status="failed",error_summary="export failed"),tmp_path)
