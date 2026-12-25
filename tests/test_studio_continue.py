"""Regression coverage for two points where the user has already done work."""

from test_studio_resume import ClientJob, _serve, _upload, fake_resume  # noqa: F401
from test_studio_team import mock_team  # noqa: F401

from app.studio import team


def test_draft_restores_edits(request, tmp_path):
    data = request.getfixturevalue("fake_resume")
    root = tmp_path / "records"
    with _serve(root) as (client, jobs):
        key = client.post("/api/jobs/pdf", content=data.pdf).json()["id"]
        job = ClientJob(client, jobs, key, data.trace)
        job.press("rename", "Corrected Title")
        job.press("manual", "https://github.com/example/manual")
        job.state("waiting")
    with _serve(root) as (client, jobs):
        job = ClientJob(client, jobs, key, data.trace)
        job.resume(job.state("interrupted"))
        state = job.state("waiting")
        assert state["title"] == "Corrected Title"
        assert state["candidates"][0]["url"] == "https://github.com/example/manual"
        assert data.extracts == 0


def test_retry_does_not_reextract(request, tmp_path, monkeypatch):
    data = request.getfixturevalue("fake_resume")
    original = team.cli.PaperAnalysisAgent
    remaining = [True]

    def factory(**kwargs):
        agent = original(**kwargs)
        if remaining:
            remaining.pop()

            def fail(**kwargs):
                raise RuntimeError("simulated failure at plan")

            agent.plan_reproduction = fail
        return agent

    monkeypatch.setattr(team.cli, "PaperAnalysisAgent", factory)
    with _serve(tmp_path / "retry") as (client, jobs):
        session, first = _upload(client, jobs, data)
        session.resume(first)
        session.press("plan")
        error = session.state("error")
        assert data.extracts == 1 and "simulated" in error["error"]
        session.resume(error)
        state = session.state("waiting")
        assert "复用" in state["prompt"]["text"]
        session.press("plan")
        assert session.state("waiting")["checkpoint"] == "review"
        assert data.extracts == 1
