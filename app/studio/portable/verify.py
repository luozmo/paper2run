"""Exercise an extracted ZIP without a developer PATH, profile or credentials."""

from __future__ import annotations

import os
import subprocess
import zipfile
from pathlib import Path


def verify(archive: Path, work: Path):
    with zipfile.ZipFile(archive) as package:
        package.extractall(work)
    root = work / archive.stem
    windows = Path(os.environ["SystemRoot"])
    env = {
        "SystemRoot": str(windows),
        "ComSpec": str(windows / "System32" / "cmd.exe"),
        "PATH": str(windows / "System32"),
        "TEMP": str(work),
        "TMP": str(work),
        "USERPROFILE": str(work),
        "LOCALAPPDATA": str(work),
        "APPDATA": str(work),
    }
    subprocess.run(
        [env["ComSpec"], "/d", "/c", "Start.cmd", "--check"],
        cwd=root,
        env=env,
        check=True,
        timeout=60,
    )
    subprocess.run(
        [
            str(root / "runtime/python.exe"),
            "-I",
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).resolve()),
        ],
        cwd=root,
        env=env,
        check=True,
        timeout=60,
    )


def check_dlls():
    import ctypes

    kernel = ctypes.windll.kernel32
    kernel.GetModuleHandleW.restype = ctypes.c_void_p
    for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        handle = kernel.GetModuleHandleW(name)
        loaded = ctypes.create_unicode_buffer(1024)
        kernel.GetModuleFileNameW(ctypes.c_void_p(handle), loaded, len(loaded))
        if Path(loaded.value) != Path.cwd() / "runtime" / name:
            raise RuntimeError(f"{name} 未从便携包加载。")


def exercise():
    import io
    import json
    import sys
    import threading
    import time
    from http.client import HTTPConnection

    import pymupdf

    from app.studio.server import Studio

    if any(not Path(p).resolve().is_relative_to(Path.cwd()) for p in sys.path):
        raise RuntimeError("解释器搜索路径超出便携包。")
    check_dlls()
    with Studio(port=0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(path, body=None):
            client = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                client.request(
                    "GET" if body is None else "POST",
                    path,
                    body,
                    headers={"X-Paper2Run": "studio"},
                )
                response = client.getresponse()
                data = response.read()
                if response.status != 200:
                    raise RuntimeError(f"{path} HTTP {response.status}")
                return (
                    json.loads(data)
                    if response.getheader("Content-Type", "").startswith(
                        "application/json"
                    )
                    else data
                )
            finally:
                client.close()

        def wait(job, state):
            end = time.monotonic() + 12
            while time.monotonic() < end:
                info = request(job)
                if info["status"] == state:
                    return info
                if info["status"] in {"error", "stopped"}:
                    raise RuntimeError(info["error"])
                time.sleep(0.05)
            raise RuntimeError(f"{job} 未达到 {state}")

        def run(data):
            new = request("/api/jobs/pdf", data)
            job = "/api/jobs/" + new["id"]
            prompt = wait(job, "waiting")["prompt"]
            reply = {"prompt": prompt["id"], "action": "finish"}
            request(job + "/decide", json.dumps(reply).encode())
            wait(job, "finished")
            return job + "/files/"

        try:
            if (
                request("/api/home")["jobs"]
                or not request("/")
                or not request("/app.js")
            ):
                raise RuntimeError("首页或任务目录检查失败。")
            with pymupdf.open() as doc:
                doc.new_page().insert_text((60, 80), "Portable extraction test\n" * 8)
                files = run(doc.tobytes())
            if not request(files + "cover").startswith(b"\x89PNG"):
                raise RuntimeError("未生成有效的 PDF 封面。")
            with zipfile.ZipFile(io.BytesIO(request(files + "word"))) as word:
                if not word.read("word/document.xml") or not request(
                    files + "markdown"
                ):
                    raise RuntimeError("报告为空。")
            print(
                f"127.0.0.1:{server.server_port} 首页、PDF、封面、Word、Markdown 通过"
            )
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    exercise()
