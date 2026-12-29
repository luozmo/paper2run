"""Exercise a real loopback model endpoint with a synthetic PDF and repository."""

import collections
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pymupdf
import pytest
from test_studio_resume import ClientJob, _serve
from test_studio_team import REPO, _plan


def catalogue():
    return json.dumps({"experiments": [
        {"experiment_name": f"{key} score", "dataset": f"dataset-{key}",
         "task": task, "expected_outputs": ["评分"], "location": "表 2"}
        for key, task in [("A", "根据气温和气压估计降雨量"), ("B", "根据温度和湿度预测明天是否会下雨")]
    ]})

from app.models import PaperMetadata, PaperReport
from app.repo_discovery import GitHubRepoDiscovery
from app.studio.provision import model, windows
from app.studio.provision.model_support import service


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(model, "_root", lambda: tmp_path / "private")
    monkeypatch.setattr(service, "_session", None)
    monkeypatch.setattr(service, "_verified", "")
    monkeypatch.setattr(
        windows,
        "probe",
        lambda: {"ready": False, "action": "", "cli": False, "restart_required": False},
    )

    def acquire(self, *, repo_url):
        assert repo_url == REPO
        repo = self.repository_root / "local-fixture"
        repo.mkdir(parents=True)
        (repo / "README.md").write_text("python train.py --epochs 2", encoding="utf8")
        return repo

    monkeypatch.setattr(GitHubRepoDiscovery, "acquire", acquire)
    captured = []
    replies = collections.deque()

    class Reply(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if (
                self.path != "/v1/models"
                or self.headers.get("Authorization")
                != "Bearer isolated-fake-credential"
            ):
                self.send_error(403)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"example-test"},{"id":"other-model"}]}')

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["content-length"])))
            captured.append((self.path, data))
            if self.headers.get("Authorization") != "Bearer isolated-fake-credential":
                self.send_error(401)
                return
            answer = (
                "OK"
                if len(captured) == 1
                else PaperReport(
                    paper=PaperMetadata(title="Simulated paper")
                ).model_dump_json()
                if len(captured) == 2
                else catalogue()
                if len(captured) == 3
                else json.dumps({
                    "metrics": [_plan()["experiment_candidates"][1]["metric"]],
                    "expected_outputs": ["评分和曲线"], "repetitions": {"count": 5},
                    "steps": _plan()["steps"], "success_definition": "within 1%",
                    "tolerance_relative": 0.01, "tolerance_reason": "fixture",
                })
                if len(captured) == 4
                else json.dumps(
                    {
                        "environment_plan": {
                            "base_image": "python:3.12",
                            "workdir": "/workspace",
                            "build_context": ".",
                            "smoke_commands": ["python --version"],
                        },
                        "dockerfile": "FROM python:3.12\nWORKDIR /workspace\n",
                    }
                )
            )
            if replies:
                answer = replies.popleft()
            if self.path.endswith("/responses"):
                frames = [
                    {"type": "response.created"},
                    {"type": "response.output_text.delta", "delta": answer[:10]},
                    {"type": "response.output_text.delta", "delta": answer[10:]},
                    {"type": "response.completed", "response": {"status": "completed"}},
                ]
                body = "".join("data: " + json.dumps(v) + "\n\n" for v in frames)
            else:
                body = json.dumps(
                    {
                        "choices": [
                            {"message": {"content": answer}, "finish_reason": "stop"}
                        ]
                    }
                )
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "text/event-stream" if data["stream"] else "application/json",
            )
            self.end_headers()
            self.wfile.write(body.encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Reply) as fake:
        worker = threading.Thread(target=fake.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{fake.server_port}/v1", captured, replies
        finally:
            fake.shutdown()
            worker.join(2)


@pytest.mark.parametrize("mode", ["responses", "chat"])
def test_plan_with_real_loopback_requests(tmp_path, endpoint, mode, monkeypatch):
    base, calls, _ = endpoint
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((30, 42), "Local test paper\n" + REPO)
        content = pdf.tobytes()
    with _serve(tmp_path / "jobs") as (client, jobs):
        draft = {
            "provider": "custom",
            "address": base,
            "protocol": mode,
            "model": "",
            "key": "isolated-fake-credential",
        }
        assert client.post("/api/setup/model/list", json=draft).status_code == 409
        result = (
            client.post("/api/setup/model/list", json={**draft, "confirm": True})
            .raise_for_status()
            .json()
        )
        assert result == {"ok": True, "models": ["example-test", "other-model"]}
        assert not calls and service.current() is None
        save = client.post(
            "/api/setup/model/save",
            json={
                "provider": "custom",
                "address": base,
                "protocol": mode,
                "model": "example-test",
                "key": "isolated-fake-credential",
            },
        )
        assert save.raise_for_status().json()["ok"] and not calls
        conn = client.get("/api/setup").raise_for_status().json()["model"]["connection"]
        client.post(
            "/api/setup/model/test",
            json={"revision": conn["revision"], "confirm": True},
        ).raise_for_status()
        assert len(calls) == 1
        key = (
            client.post("/api/jobs/pdf", content=content)
            .raise_for_status()
            .json()["id"]
        )
        session = ClientJob(client, jobs, key, [])
        session.press("choose", REPO)
        session.resume(session.state("finished"))
        session.press("finish")
        assert len(calls) == 1
        session.resume(session.state("finished"))
        session.press("plan")
        state = session.state("waiting")
        assert (
            state["checkpoint"] == "review"
            and state["plan"]["experiment_name"] == "A score"
        )
        assert len(calls) == 3
        assert "大学生" in json.dumps(calls[2], ensure_ascii=False)
        assert "预测明天" in state["experiment_notes"]["E2"]["task"]
        assert all(packet["model"] == "example-test" for _, packet in calls)
        assert all(
            path
            == "/v1/" + ("responses" if mode == "responses" else "chat/completions")
            for path, _ in calls
        )
        assert "isolated-fake-credential" not in json.dumps(state)
        # Exercise environment planning, without actually starting Docker.
        from app.studio import recovery, environments
        monkeypatch.setattr(environments, "inspect_space", lambda *args, **kwargs: None)
        readiness = iter([True, False])
        monkeypatch.setattr(recovery, "local_ready", lambda *a, **kw: next(readiness))
        session.press("approve", "E2")
        assert session.state("finished")["plan"]["experiment_name"] == "B score"
        assert session.state("finished")["checkpoint"] == "build"
        assert len(calls) == 5
        detail = json.dumps(calls[3], ensure_ascii=False)
        assert "B score" in detail and "A score" not in detail
        assert "score-B" in json.dumps(calls[4], ensure_ascii=False)
        assert session.job.state["experiment_notes"]["E2"]["repetitions"]["count"] == 5
        assert session.job.state["experiment_notes"]["E1"]["needs_detail"]
        assert (
            (session.job.workspace / "environment" / "Dockerfile")
            .read_text(encoding="utf-8")
            .startswith("FROM python:3.12")
        )
        for path in session.job.directory.rglob("*"):
            if path.is_file():
                assert b"isolated-fake-credential" not in path.read_bytes()


def test_bad_plan_retries_only_planning(tmp_path, endpoint):
    base, calls, replies = endpoint
    replies.extend(
        [
            PaperReport(paper=PaperMetadata(title="Synthetic test")).model_dump_json(),
            '{"unrelated":"private_response_marker"}',
            catalogue(),
        ]
    )
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((30, 42), "Local test paper\n" + REPO)
        content = pdf.tobytes()
    with _serve(tmp_path / "jobs") as (client, jobs):
        client.post(
            "/api/setup/model/save",
            json={
                "provider": "custom",
                "address": base,
                "protocol": "responses",
                "model": "example-test",
                "key": "isolated-fake-credential",
            },
        ).raise_for_status()
        key = (
            client.post("/api/jobs/pdf", content=content)
            .raise_for_status()
            .json()["id"]
        )
        session = ClientJob(client, jobs, key, [])
        session.press("choose", REPO)
        session.resume(session.state("finished"))
        session.press("plan")
        failure = session.state("error")
        assert len(calls) == 2 and "已保存" in failure["error"]
        assert "private_response_marker" not in json.dumps(failure)
        session.resume(failure)
        retry = session.state("waiting")
        assert retry["prompt"]["actions"] == ["approve", "revise"]
        assert len(calls) == 3
        assert session.state("waiting")["checkpoint"] == "review"
        assert len(calls) == 3
        session.press("approve", "E1")
        stopped = session.state("finished")
        assert stopped["checkpoint"] == "environment"
        assert stopped["blocker"] == "connection"
        assert len(calls) == 3
