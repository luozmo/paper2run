import httpx
import pytest
from types import SimpleNamespace

from app.studio import agent_sources,agent_run

def test_same_repo_failover(monkeypatch,tmp_path):
    monkeypatch.setattr(agent_sources, "room", lambda _: 1024**2)
    calls=[]
    def send(request):
        calls.append(request.url.host)
        if request.url.host=="raw.githubusercontent.com":
            raise httpx.ConnectError("connection closed")
        assert str(request.url)=="https://api.github.com/repos/example/project/contents/data/input.tsv?ref=dev"
        assert request.headers["Accept"]=="application/vnd.github.raw+json"
        return httpx.Response(200, content=b"data")
    client=httpx.Client
    monkeypatch.setattr(httpx,"Client",lambda **kw:client(transport=httpx.MockTransport(send),**kw))
    url="https://raw.githubusercontent.com/example/project/refs/heads/dev/data/input.tsv"
    agent_sources.fetch({"url":url,"save":"input.tsv"},tmp_path,lambda:None)
    assert calls==["raw.githubusercontent.com","api.github.com"]
    assert (tmp_path/"input.tsv").read_bytes()==b"data"


def test_same_revision_examples_only():
    base=dict(recipe=dict(run="python train.py"),runs=[dict(value=0.8)],revision="x")
    rows={"this":base,"sibling":base,"different":dict(base,revision="y"),"failed":dict(base,runs=[])}
    job=SimpleNamespace(index="this",parent=SimpleNamespace(state=dict(queue=dict(rows=rows))))
    assert agent_run.related_runs(job)==[base["recipe"]]


def test_selected_experiment_uses_its_own_criteria():
    from app.reproduction.models import ReproductionPlan
    from scripts.run_paper import _select_reproduction_candidate
    from test_studio_team import _plan
    plan=ReproductionPlan.model_validate(_plan())
    plan.success_definition="previous target only"
    other=_select_reproduction_candidate(plan,"B")
    assert other.experiment_name in other.success_definition
    assert "previous target" not in other.success_definition


def test_interrupted_download_survives_until_saved():
    action=dict(url="https://raw.githubusercontent.com/org/project/main/input",save="input")
    history=[dict(action=action,result={"blocked":"connection"})]
    assert not agent_run.pending_downloads(history)
    assert agent_run.pending_downloads(history,include_network=True)=={"input":action}
    history.append(dict(action=action,result={"file":"input"}))
    assert not agent_run.pending_downloads(history,include_network=True)


def test_retry_restores_only_selected_detail():
    from app.reproduction.models import ReproductionPlan
    from app.studio.team import selected_plan
    from app.studio.protocol import execution_plan
    from test_studio_team import _plan

    base = ReproductionPlan.model_validate(_plan())
    base.steps[0].goal = "unrelated experiment"
    detail = dict(steps=[dict(id="1", goal="freeze the split")],
                  success_definition="evaluate held-out samples",
                  risks=["possible overlap"], tolerance_relative=0.03)
    job = SimpleNamespace(state={"experiment_notes": {"B": {"protocol_detail": detail}}})
    selected = selected_plan(job, base, "B")
    payload = execution_plan(selected)
    assert payload["steps"][0]["goal"] == "freeze the split"
    assert payload["risks"] == detail["risks"]
    assert payload["success_definition"] == detail["success_definition"]
    assert payload["tolerance_relative"] == 0.03
    assert "experiment_candidates" not in payload
    assert base.steps[0].goal == "unrelated experiment"


@pytest.mark.parametrize("url",["https://cdn.jsdelivr.net/npm/other","http://cdn.jsdelivr.net/gh/a/b@v1/data",
    "https://cdn.jsdelivr.net/gh/a/b@v1/../file","https://unrelated.example.com/a/b/dev/data"])
def test_other_hosts_not_included(url):
    assert agent_sources._github_content(url) is None
    with pytest.raises(ValueError):
        agent_sources._check(url)


def test_no_mirror_for_denied_request(monkeypatch,tmp_path):
    calls=[]
    def denied(req):
        calls.append(req.url)
        return httpx.Response(403)
    client=httpx.Client
    monkeypatch.setattr(httpx,"Client",lambda **kw:client(transport=httpx.MockTransport(denied),**kw))
    with pytest.raises(httpx.HTTPStatusError):
        agent_sources.fetch(dict(url="https://raw.githubusercontent.com/org/proj/main/example.csv"),tmp_path,lambda:None)
    assert len(calls)==1


def test_file_not_found_and_api_limit_both_reach_agent(monkeypatch, tmp_path):
    def send(req):
        if req.url.host == "raw.githubusercontent.com":
            return httpx.Response(404)
        assert req.url.host == "api.github.com"
        return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(send), **kw))
    with pytest.raises(httpx.HTTPStatusError) as error:
        agent_sources.fetch({"url":"https://raw.githubusercontent.com/org/proj/main/example.csv"}, tmp_path, lambda:None)
    reason = agent_run.failure_reason(error.value)
    assert "raw.githubusercontent.com HTTP 404" in reason
    assert "api.github.com HTTP 403" in reason
    assert "剩余请求为零" in reason
