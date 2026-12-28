"""Observe supported Python reads inside the existing offline runner."""

import json
from pathlib import Path

from .jobs import save_json


_OBSERVER = r"""
import hashlib, json, os, runpy, sys
from pathlib import Path

root = Path(sys.argv[1])
files = json.loads(sys.argv[2])
entry = sys.argv[3]
sys.argv = sys.argv[3:]
sys.path.insert(0, str(Path(entry).resolve().parent))
seen = []
opened = set()

def audit(event, args):
    if event != "open" or not isinstance(args[0], (str, bytes)):
        return
    name = os.path.abspath(os.fsdecode(args[0]))
    if name.startswith(str(root) + "/") and not name.endswith((".py", ".pyc")):
        opened.add(os.path.relpath(name, root))

rows = {}
values = {}
uses = {}
import ast
sites = {}
read = Path.read_bytes

def checked(path):
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        return read(path)
    name = resolved.relative_to(root).as_posix()
    if files is not None and name not in files:
        raise SystemExit("Unapproved data input")
    data = read(path)
    if files is not None and hashlib.sha256(data).hexdigest() != files[name]:
        raise SystemExit("Input changed")
    if name not in seen:
        if files is not None and name != list(files)[len(seen)]:
            raise SystemExit("Unexpected input order")
        seen.append(name)
    return data

def trace(frame, event, arg):
    if frame.f_code.co_filename.startswith("<") or not os.path.abspath(frame.f_code.co_filename).startswith(str(root) + "/"):
        return
    if event == "call" and frame.f_code.co_name == "<genexpr>":
        source = frame.f_code.co_filename
        if source not in sites:
            nodes = ast.walk(ast.parse(Path(source).read_text()))
            sites[source] = {
                n.lineno: n.generators[0].iter.id for n in nodes
                if isinstance(n, ast.GeneratorExp) and len(n.generators)==1
                and isinstance(n.generators[0].iter, ast.Name)
                and isinstance(n.generators[0].target, ast.Name)
                and any(isinstance(x,ast.Subscript) and isinstance(x.slice,ast.Name)
                        and x.slice.id==n.generators[0].target.id for x in ast.walk(n.elt))
            }
        role = sites[source].get(frame.f_code.co_firstlineno)
        if role in ("train","test"):
            uses.setdefault(role,[])
    if event == "return" and frame.f_code.co_name == "<genexpr>":
        role = sites.get(frame.f_code.co_filename, {}).get(frame.f_code.co_firstlineno)
        if role in uses and arg is not None:
            index = next((v for k,v in frame.f_locals.items() if type(v) is int),None)
            if index is not None and len(uses[role]) < 4096:
                uses[role].append(index)
    if event in ("line","return"):
        for key, value in frame.f_locals.items():
            if key in ("train","test","train_idx","test_idx") and type(value) in (list,tuple) and len(value) <= 4096 and all(type(i) is int for i in value):
                rows[key.split("_")[0]]=list(value)
            if key in ("gain","prediction","score") and type(value) in (int,float):
                values[key]=value
    return trace

Path.read_bytes = checked
sys.addaudithook(audit)
sys.settrace(trace)
runpy.run_path(entry, run_name="__main__")
sys.settrace(None)
print("PAPER2RUN_FACTS", json.dumps(dict(paths=seen,rows=rows,values=values,uses=uses,
      incomplete=bool(opened.difference(seen)))), flush=True)
print("PAPER2RUN_READS", json.dumps(seen), flush=True)
"""


def observe(request, hashes):
    command = request.command
    if (
        request.pipeline
        or request.writable_copy
        or request.patches
        or len(command) < 2
        or not command[1].endswith(".py")
        or request.network_enabled
        or len(request.mounts) != 1
        or not request.mounts[0].read_only
        or request.mounts[0].container_path != request.workdir
    ):
        raise ValueError("无法在当前隔离方式下核对数据。")
    return request.model_copy(
        update={
            "command": [
                command[0],
                "-c",
                _OBSERVER,
                request.workdir,
                json.dumps(hashes),
                *command[1:],
            ]
        }
    )


def original_request(request):
    """Expose the selected Python entry to repair, keeping its sandbox settings."""
    command = request.command
    if len(command) >= 6 and command[1:4] == ["-c", _OBSERVER, request.workdir]:
        return request.model_copy(update={"command": [command[0], *command[5:]]})
    return request


def facts(result):
    if result.status != "success" or not result.stdout_path:
        return None
    lines = (
        Path(result.stdout_path)
        .read_text(encoding="utf-8", errors="replace")
        .splitlines()
    )
    records = [
        line.partition(" ")[2] for line in lines if line.startswith("PAPER2RUN_FACTS ")
    ]
    if len(records) != 1:
        return None
    try:
        value = json.loads(records[0])
        if not isinstance(value, dict) or not isinstance(value.get("paths"), list):
            return None
        return value
    except (ValueError, RecursionError):
        return None


def receipt(job, result, hashes):
    """A read receipt alone cannot prove that the values reached a calculation."""
    if result.status != "success" or not result.stdout_path:
        return
    with Path(result.stdout_path).open(encoding="utf-8", errors="replace") as log:
        for line in log:
            if line.startswith("PAPER2RUN_READS "):
                try:
                    seen = json.loads(line.partition(" ")[2])
                except ValueError:
                    return
                if seen == list(hashes):
                    save_json(
                        job.workspace / "planning" / "observed-reads.json",
                        {"run_id": job.current.id, "inputs": hashes},
                    )
                return


def probe(job, repo, spec, runner):
    """Run only the selected entry, with the original directory layout and no network."""
    from app.reproduction.models import RunRequest
    from . import data_inputs, input_tools

    job.check()
    request = RunRequest(
        image_tag=spec.image_tag,
        command=spec.experiment_command,
        workdir=spec.workdir,
        subdir=spec.experiment_subdir,
        mounts=spec.mounts,
        device="cpu",
        timeout_seconds=min(20, spec.timeout_seconds),
    )
    if spec.pipeline or spec.writable_copy or spec.device == "cuda":
        return None
    before = input_tools.replay(repo, spec)
    if before.blocked or data_inputs.notes(repo, job_plan(job), before):
        return None
    result = runner.run(request=observe(request, None))
    job.check()
    if result.status == "timeout":
        return {
            "paths": [],
            "incomplete": True,
            "trial": {"status": "timeout", "seconds": result.duration_seconds,
                      "limit": request.timeout_seconds, "measurements": []},
        }
    if result.status == "failed" and result.exit_code not in (None, 125, 126, 127):
        # The interpreter ran. Its failure belongs to runtime diagnosis.
        return {"paths": [], "incomplete": True,
                "trial": {"status": "failed", "seconds": result.duration_seconds, "measurements": []}}
    if result.status != "success":
        return None
    record = facts(result) or {"paths": [], "incomplete": True}
    if not all(
        isinstance(p, str) and input_tools.local_file(repo, p) for p in record["paths"]
    ):
        return None
    record["image_id"] = job.state.get("image_id")
    record["trial"] = {"status": result.status, "seconds": result.duration_seconds}
    record["trial"]["measurements"] = []
    for target in spec.metric_targets:
        reading = runner_metric(target, result)
        if reading:
            record["trial"]["measurements"].append(
                {"name": reading.name, "value": reading.value, "unit": reading.unit}
            )
    return record


def runner_metric(target, result):
    import re

    from app.reproduction.metrics import DefaultMetricExtractor
    from app.models import Evidence
    from app.reproduction.models import MetricObservation

    reading = DefaultMetricExtractor().extract(target=target, run=result)
    if reading or not result.stdout_path:
        return reading
    # A single test score is not the paper's aggregate.
    f1 = re.search(r"(?i)f[ _-]?1(?!\d)", target.name)
    if not f1 and not re.search(r"准确率|正确率|\bacc(?:uracy)?\b", target.name, re.I):
        return None
    label = r"f[ _-]?1" if f1 else r"acc(?:uracy)?"
    text = Path(result.stdout_path).read_text(encoding="utf-8", errors="replace")
    matches = list(re.finditer(
        rf"(?i)\btest[ \t_-]+{label}\s*[:=]\s*(\d+(?:\.\d+)?)([ \t]*%)?(?![\w.%])",
        text,
    ))
    if len(matches) != 1:
        return None
    match = matches[0]
    value = float(match[1])
    if not match[2]:
        if value > 1:
            return None
        if not f1 or target.unit == "%":
            value = round(value * 100, 10)
    elif f1 and target.unit != "%":
        return None
    if value > 100:
        return None
    return MetricObservation(
        name="单次测试 F1" if f1 else "单次测试准确率", value=value, unit=target.unit if f1 else "%", raw_text=match[0],
        source=Evidence(kind="run_log", locator=result.stdout_path, quote=match[0]),
    )


class ObservedMetrics:
    def extract(self, *, target, run):
        return runner_metric(target, run)


def job_plan(job):
    from app.reproduction import ReproductionPlan

    return ReproductionPlan.model_validate(job.state["plan"])


def compare_usage(repo, observed, actual, target, measurement):
    """Use independent protocol evidence. An observed file list alone is insufficient."""
    import re

    if not actual or not observed:
        return "unproven"
    rows = actual.get("rows", {})
    if not rows or rows != actual.get("uses"):
        return "unproven"
    train, test = rows.get("train"), rows.get("test")
    if not train or not test:
        return "unproven"
    if set(train) & set(test):
        return "mismatch"
    # A documented, consecutive, one-based holdout is one supported protocol.
    from .data_inputs import notes
    from .input_scan import Reads
    from types import SimpleNamespace

    evidence = Reads()
    notes(
        repo,
        SimpleNamespace(dataset="", risks=[], requires_human_approval=[]),
        evidence,
    )
    text = " ".join(evidence.documented)
    from .input_scan import local_file

    for name in ("DATA.md", "README.md"):
        path = local_file(repo, name)
        if path and path.is_file() and path.stat().st_size < 600000:
            text += "\n" + path.read_text(encoding="utf8", errors="replace")
    match = re.search(
        r"(?i)\b(?:days?|rows?)\s+(\d+)\s+(?:and|to|-)\s+(\d+)\s+for training,\s*(\d+)\s+(?:and|to|-)\s+(\d+)\s+for testing",
        text,
    )
    if not match:
        return "unproven"
    a, b, c, d = map(int, match.groups())
    if not 0 < a <= b < c <= d <= 4096:
        return "unproven"
    if train != list(range(a - 1, b)) or test != list(range(c - 1, d)):
        return "mismatch"
    if (
        not actual.get("paths")
        or any(actual.get(k) != observed.get(k) for k in ("paths", "rows", "uses"))
        or actual.get("incomplete", True)
        or observed.get("incomplete", True)
        or not measurement
        or measurement.name != target.name
        or measurement.unit != target.unit
    ):
        return "unproven"
    if not re.search(r"(?i)\btest\b|测试", measurement.raw_text) or re.search(
        r"(?i)train|训练", measurement.raw_text
    ):
        return "unproven"
    if not any(
        re.search(r"(?i)\bsingle run\b|单次", item.locator or "")
        for item in target.evidence
    ):
        return "unproven"
    if actual.get("values", {}).get("score") != measurement.value:
        return "unproven"
    return "confirmed"
