"""Bounded evidence and independent replay. Never import experiment modules."""

import ast
import json
import re
from itertools import islice
from pathlib import Path

from .input_scan import _Scanner, _name, inspect_inputs, local_file
from .jobs import check_active
from .repair import public_read


class Replay(_Scanner):
    """Resolve configuration-backed selectors after the initial scan."""

    def value(self, node, scope, depth=0):
        if depth > 14 or self.steps > 45000:
            return None
        if isinstance(node, ast.JoinedStr) and any(
            isinstance(part, ast.FormattedValue) and part.format_spec
            for part in node.values
        ):
            parts = []
            for part in node.values:
                if isinstance(part, ast.Constant):
                    parts.append(part.value)
                    continue
                value = self.value(part.value, scope, depth + 1)
                fmt = ""
                if part.format_spec:
                    fmt = "".join(
                        str(x.value)
                        for x in part.format_spec.values
                        if isinstance(x, ast.Constant)
                    )
                    if not re.fullmatch(r"0[1-8]d", fmt) or not isinstance(value, int):
                        return None
                if not isinstance(value, (int, str)):
                    return None
                parts.append(format(value, fmt))
            return "".join(parts)[:1200]
        if isinstance(node, ast.Call):
            name = _name(node.func)
            if name in {"json.loads", "tomllib.loads"} and len(node.args) == 1:
                read = node.args[0]
                if isinstance(read, ast.Call) and _name(read.func).endswith(
                    ".read_text"
                ):
                    path = self._path(self.value(read.func.value, scope, depth + 1))
                    file = local_file(self.root, path)
                    if file and file.is_file() and file.stat().st_size <= 65536:
                        text = file.read_text(encoding="utf-8")
                        self.out.configs[path] = text
                        if name == "json.loads":
                            return json.loads(text)
                        import tomllib

                        return tomllib.loads(text)
            if name == "int" and len(node.args) == 1:
                value = self.value(node.args[0], scope, depth + 1)
                if (
                    isinstance(value, (str, int))
                    and str(value).isdigit()
                    and len(str(value)) < 10
                ):
                    return int(value)
        if isinstance(node, ast.Subscript):
            obj = self.value(node.value, scope, depth + 1)
            key = self.value(node.slice, scope, depth + 1)
            if isinstance(obj, dict) and isinstance(key, (str, int)):
                result = obj.get(key)
                return (
                    tuple(result)
                    if isinstance(result, list) and len(result) <= 64
                    else result
                )
        return super().value(node, scope, depth)

    def call(self, node, scope, depth):
        if _name(node.func).endswith(".read_text"):
            path = self._path(self.value(node.func.value, scope))
            if path in self.out.configs:
                return
        super().call(node, scope, depth)


def replay(repo, spec):
    return inspect_inputs(
        repo,
        spec.experiment_command,
        spec.experiment_subdir,
        spec.workdir,
        getattr(spec.pipeline, "before", []) or [],
        scanner_type=Replay,
    )


def excerpt(text):
    return public_read(text)[:4096]


def inventory(repo):
    refs = {}
    for path in islice(repo.rglob("*"), 1500):
        check_active()
        name = path.relative_to(repo).as_posix()
        if not local_file(repo, name):
            continue
        if path.is_dir() or path.suffix in {
            ".py",
            ".md",
            ".json",
            ".toml",
            ".cfg",
            ".yaml",
        }:
            refs[name] = path
    return refs


def inspect(refs, query):
    if not isinstance(query, dict) or set(query) - {"tool", "id", "key", "line"}:
        return {"error": "invalid_query"}
    name = query.get("id")
    path = refs.get(name) if isinstance(name, str) else None
    if not path:
        return {"error": "unknown_reference"}
    tool = query.get("tool")
    if tool == "list_group" and path.is_dir():
        entries = [
            p.name for p in islice(path.iterdir(), 81) if local_file(path, p.name)
        ]
        return {"id": name, "entries": entries[:80], "truncated": len(entries) > 80}
    if not path.is_file() or path.stat().st_size > 65536:
        return {"error": "unavailable"}
    text = path.read_text(encoding="utf-8")
    if tool == "read_config" and path.suffix in {".json", ".toml"}:
        if path.suffix == ".toml":
            import tomllib

            value = tomllib.loads(text)
        else:
            value = json.loads(text)
        for key in query.get("key", "").split("."):
            if not isinstance(value, dict) or key not in value:
                return {"error": "unknown_key"}
            value = value[key]
        return {"id": name, "value": excerpt(json.dumps(value, ensure_ascii=False))}
    if tool in {"read_excerpt", "trace_call"} and path.suffix in {".py", ".md"}:
        start = max(0, int(query.get("line", 1)) - 1)
        return {
            "id": name,
            "line": start + 1,
            "text": excerpt("\n".join(text.splitlines()[start : start + 80])),
        }
    return {"error": "unsupported_tool"}


def verify(repo, spec, proposed, known, *, observation=None):
    """Check a proposal against program observations or a complete static replay."""
    if (
        not isinstance(proposed, list)
        or not 0 < len(proposed) <= 256
        or any(not isinstance(p, str) or not local_file(repo, p) for p in proposed)
    ):
        return None, {"code": "unsafe_target"}
    absent = [p for p in proposed if not (repo / p).is_file()]
    if absent:
        return None, {"code": "path_absent", "paths": absent[:8]}
    reads = replay(repo, spec)
    if reads.blocked:
        return None, {"code": "unsafe_target"}
    if observation:
        actual = observation["paths"]
        if not isinstance(actual, list) or not actual:
            return None, {"code": "unresolved_selector"}
        if proposed != actual:
            # A trace can omit reads. Extra local files in an otherwise
            # order-preserving proposal are not evidence of a wrong selection.
            candidates = iter(proposed)
            if all(path in candidates for path in actual):
                return None, {"code": "partial_observation"}
            return None, {"code": "read_mismatch", "observed": actual}
        if not (set(known.paths) - reads.configs.keys()).issubset(actual):
            return None, {"code": "conflict"}
        if not reads.unknown and reads.paths and list(reads.paths) != actual:
            return None, {"code": "conflict"}
        from .input_scan import Reads

        return Reads(
            paths=dict.fromkeys(actual, "observed"),
            scripts=reads.scripts,
            configs=reads.configs,
            unresolved=reads.unresolved,
        ), None
    if reads.unknown or not reads.paths:
        return None, {
            "code": "unresolved_selector",
            "locations": sorted(reads.unresolved),
        }
    expected = list(reads.paths)
    if not (set(known.paths) - reads.configs.keys()).issubset(expected):
        return None, {"code": "conflict"}
    if len(proposed) < len(expected):
        return None, {
            "code": "uncovered_read",
            "required": len(expected),
            "locations": sorted(known.unresolved),
            "args": spec.experiment_command[2:],
        }
    if proposed != expected:
        return None, {
            "code": "group_mismatch",
            "positions": [
                i for i, (a, b) in enumerate(zip(proposed, expected)) if a != b
            ],
            "required": len(expected),
        }
    return reads, None


def run_check(job, repo, spec, runner, source):
    """Run a bounded Python check in a disposable, read-only view of the project."""
    import tempfile
    import shutil
    from app.reproduction.models import RunRequest
    from .input_scan import SENSITIVE

    if (
        not runner
        or not job.current.started
        or not isinstance(source, str)
        or len(source.encode()) > 8192
        or not source.strip()
    ):
        return {"error": "check_unavailable"}
    ast.parse(source)
    with tempfile.TemporaryDirectory(dir=job.workspace) as tmp:
        root = Path(tmp)
        size = 0
        for path in repo.rglob("*"):
            job.check()
            name = path.relative_to(repo).as_posix()
            if SENSITIVE.search(name) or not path.is_file():
                continue
            if not local_file(repo, name):
                return {"error": "unsafe_path"}
            size += path.stat().st_size
            if size > 128 * 1024**2:
                return {"error": "copy_limit"}
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        script = root / "p2r_check.py"
        with script.open("x", encoding="utf8") as out:
            out.write(source)
        mount = spec.mounts[0].model_copy(update={"host_path": str(root)})
        request = RunRequest(
            image_tag=spec.image_tag,
            workdir=spec.workdir,
            subdir=getattr(spec, "experiment_subdir", getattr(spec, "subdir", ".")),
            mounts=[mount],
            command=[
                "python",
                spec.workdir + "/p2r_check.py",
                *(getattr(spec, "experiment_command", getattr(spec, "command", [])) or [])[2:],
            ],
            timeout_seconds=min(15, spec.timeout_seconds),
        )
        sandbox = type(runner)(
            workspace=job.workspace,
            repository_path=root,
            docker_bin=runner.docker,
            cpus=1,
            memory_mb=512,
        )
        sandbox.register_cancel = job.current.register_cancel
        result = sandbox.run(request=request)
        job.check()
        return {
            "status": result.status,
            "exit": result.exit_code,
            "seconds": result.duration_seconds,
            "output": excerpt(
                Path(result.stdout_path).read_text(encoding="utf8", errors="replace")
            )[:1000]
            if result.stdout_path
            else "",
            "error": excerpt(result.error_summary or "")[:600],
        }
