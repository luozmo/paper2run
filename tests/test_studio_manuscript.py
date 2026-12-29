import io
import json
import zipfile

import pytest
from docx import Document

from app.studio import manuscript as m
from app.studio.jobs import Conflict, Job
from app.studio.result_export import export


@pytest.fixture
def job(tmp_path):
    experiment = dict(candidate_id="a", experiment_name="Test", metrics=[
        dict(name="Accuracy", unit="%", paper_value=80),
        dict(name="Spread", unit="pp", paper_value=2),
    ])
    points = [dict(name=name, unit="%", value=81, derived=i == 2)
              for i, name in enumerate(["Accuracy", "Spread", "Observed"])]
    row = dict(id="a", batch="a"*32, runs=[dict(measurements=points, seed=4)])
    return Job(tmp_path, dict(id="c"*16, title="Study https://example.org/paper", version=1,
        status="running", events=[], queue=dict(rows={"a": row, "b": dict(id="b", runs=[])}),
        plan=dict(experiment_candidates=[experiment, dict(candidate_id="b", experiment_name="Unused")])))


def answer(actual="G1.R1.M1"):
    return json.dumps(dict(title="The title", abstract="Overall finding", conclusion="What changed",
        sections=[dict(heading="Evidence", groups=["G1"], paragraphs=["Agent prose"],
                       table=[["Observed score", actual, "G1.P1"]])], gaps={}))


def test_report_uses_agent_and_invalidates_on_new_observation(job):
    calls = []
    def author(prompt, *args):
        calls.append(prompt)
        if len(calls) == 1:
            evidence = json.loads(prompt.splitlines()[-1])
            assert evidence["paper"].endswith("https://example.org/paper")
            assert list(evidence["groups"]) == ["G1"]
            return answer("G2.R1.M1")
        assert "G2.R1.M1" in prompt
        return answer()

    m.write(job, author)
    m.write(job, author)
    doc = Document(io.BytesIO(export(job, "report")[0]))
    assert len(calls) == 2
    assert "Agent prose" in [p.text for p in doc.paragraphs]
    assert [c.text for c in doc.tables[0].rows[1].cells] == ["Observed score", "81%", "80%"]
    with zipfile.ZipFile(io.BytesIO(export(job, "data")[0])) as bundle:
        csv = bundle.read("measurements.csv").decode("utf-8-sig")
        assert "Spread" not in csv and "Observed" in csv
        assert len(csv.splitlines()) == 2
    job.state["queue"]["rows"]["a"]["runs"].append(dict(measurements=[]))
    with pytest.raises(Conflict):
        export(job, "report")


def test_approximation_is_disclosed_even_when_prose_omits_it(job):
    note = "Fixed independent holdout"
    job.state["queue"]["rows"]["a"]["runs"][0]["deviation"] = note
    def author(prompt, *args):
        assert note in prompt
        return answer()
    m.write(job, author)
    doc = Document(io.BytesIO(export(job, "report")[0]))
    assert any(note in p.text for p in doc.paragraphs)
    with zipfile.ZipFile(io.BytesIO(export(job, "data")[0])) as bundle:
        assert note in bundle.read("measurements.csv").decode("utf-8-sig")
        assert note in bundle.read("experiments.json").decode()


def test_invalid_draft_keeps_data_available(job):
    m.write(job, lambda *args: "broken")
    assert job.state["report_error"]
    with pytest.raises(Conflict):
        export(job, "report")
    assert export(job, "data")[0].startswith(b"PK")
    assert "private" not in m.clean(r"C:\private\example.txt")
