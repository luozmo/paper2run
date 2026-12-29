import hashlib
import json
import threading

import httpx
import pymupdf
import pytest

from app.studio import quartet
from app.studio.check_reference import wait
from app.studio.jobs import Conflict, Jobs
from app.studio.server import Studio, import_record, save_dataset


@pytest.mark.parametrize(
    ("data", "text"),
    [(b"[]", "单份"), (b"{", "UTF-8"), (b"{}", "项目格式")],
)
def test_invalid_file_can_start_again(tmp_path, data, text):
    jobs = Jobs(tmp_path)
    job = jobs.start("import", "记录", lambda job: import_record(job, data))
    assert text in wait(job, "error")["error"]
    assert wait(jobs.start("test", "test", lambda job: None), "finished")["error"] == ""


def test_unexpected_failure_is_durable(tmp_path):
    def fail(job):
        job.log("测试", "开始")
        raise RuntimeError("中断")

    entry = Jobs(tmp_path).start("test", "记录", fail)
    assert wait(entry, "error")["error"] == "中断"
    assert Jobs(tmp_path).list()[0]["status"] == "error"


def test_missing_cover_is_rendered_from_task_pdf(tmp_path):
    def prepare(job):
        with pymupdf.open() as pdf:
            pdf.new_page(width=600, height=800).insert_text((40, 40), "First page")
            pdf.save(job.directory / "paper.pdf")
        job.update(has_cover=True, pages=1)

    with Studio(0, root=tmp_path, evaluation=tmp_path / "none") as server:
        job = server.jobs.start("test", "PDF", prepare)
        key = wait(job, "finished")["id"]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
            ) as client:
                response = client.get(f"/api/jobs/{key}/files/cover")
                assert response.status_code == 200
                assert response.headers["content-type"] == "image/png"
                image = pymupdf.Pixmap(response.content)
                assert (image.width, image.height) == (375, 500)
        finally:
            server.shutdown()
            thread.join()


def test_restart_keeps_original_state(tmp_path):
    with Studio(0, root=tmp_path, evaluation=tmp_path / "none") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}",
                headers={"X-Paper2Run": "studio"},
                trust_env=False,
            ) as client:
                data = quartet.plan_for().model_dump_json().encode()
                key = (
                    client.post("/api/jobs/import", content=data)
                    .raise_for_status()
                    .json()["id"]
                )
                first = server.jobs.jobs[key]
                prompt = wait(first, "waiting")["prompt"]
                first.stop()
                stopped = wait(first, "stopped")
                other = (
                    client.post(f"/api/jobs/{key}/restart")
                    .raise_for_status()
                    .json()["id"]
                )
                assert other != key
                new = server.jobs.jobs[other]
                new_prompt = wait(new, "waiting")["prompt"]
                assert prompt["id"] != new_prompt["id"]
                new.decide(
                    {"prompt": new_prompt["id"], "action": "approve", "value": "D"}
                )
                assert wait(new, "finished")["plan"]["selected_experiment_id"] == "D"
                assert first.snapshot() == stopped
                assert client.get(f"/api/jobs/{key}/files/original").status_code == 404
                assert (first.workspace / "import.json").read_bytes() == data
        finally:
            server.shutdown()
            thread.join()


def test_new_branch_result_on_old_checkout(tmp_path):
    obj = {
        "experiment_name": "test",
        "status": "incomplete",
        "stages": [],
        "experiment_run": {"command": ["python"], "status": "success", "exit_code": 0},
        "warnings": ["单位待复核"],
    }
    payload = json.dumps(obj).encode()
    job = Jobs(tmp_path).start("import", "记录", lambda j: import_record(j, payload))
    result = wait(job, "finished")["result"]
    assert result["warnings"] == obj["warnings"]
    assert result["verdict"] is None
    assert (job.workspace / "import.json").read_bytes() == payload


def test_local_data_after_review_only(tmp_path):
    content = b"x,y\n1,4\n2,9"
    request = {
        "target_relative_path": "dataset/B.csv",
        "expected_sha256": hashlib.sha256(content).hexdigest(),
    }
    job = Jobs(tmp_path).start(
        "dsh",
        "test",
        lambda j: j.ask(
            "实验执行",
            "准备数据",
            ["recheck"],
            execution={"dataset": request, "data_check": {"state": "single"}},
        ),
    )
    token = wait(job, "waiting")["prompt"]["id"]
    dest = job.workspace / "dataset/B.csv"
    with pytest.raises(Conflict):
        save_dataset(job, "old", content)
    with pytest.raises(ValueError, match="校验值"):
        save_dataset(job, token, b"wrong")
    assert not dest.exists()
    dest.parent.mkdir(exist_ok=True)
    dest.write_bytes(b"existing")
    with pytest.raises(Conflict, match="保留"):
        save_dataset(job, token, content)
    assert dest.read_bytes() == b"existing"
    dest.unlink()
    save_dataset(job, token, content)
    assert dest.read_bytes() == content and job.snapshot()["status"] == "waiting"
    job.decide({"action": "recheck", "prompt": token})
    wait(job, "finished")
    with pytest.raises(Conflict):
        save_dataset(job, token, content)
