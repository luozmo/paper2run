"""Generate small, deterministic edits from repository-local traceback frames."""
from __future__ import annotations

import ast
import difflib
import hashlib
import re
from pathlib import Path

from app.reproduction.commands import checked_directory
from app.reproduction.models import RunRequest, SourceEdit

_FRAME = re.compile(r'File "([^"\r\n]+\.py)", line (\d{1,8})')


def _cpu_edits(data: bytes):
    tree = ast.parse(data.decode("utf-8"))
    lines = data.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    guarded = {
        child for guard in ast.walk(tree)
        if isinstance(guard, ast.If) and isinstance(guard.test, ast.Call)
        and ast.unparse(guard.test) == "torch.cuda.is_available()"
        for statement in guard.body for child in ast.walk(statement)
    }
    for node in ast.walk(tree):
        if node in guarded:
            continue
        if not isinstance(node, ast.Call):
            continue
        args = [kw.value for kw in node.keywords if kw.arg == "device"]
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"to", "device"} and node.args:
            if (node.func.attr == "to" or
                    isinstance(node.func.value, ast.Name) and node.func.value.id == "torch"):
                args.append(node.args[0])
        for arg in args:
            if isinstance(arg, ast.Constant) and re.fullmatch(r"cuda(?::\d+)?", str(arg.value)):
                start = offsets[arg.lineno-1] + arg.col_offset
                yield start, offsets[arg.end_lineno-1] + arg.end_col_offset, "'cpu'"
        if not isinstance(node.func, ast.Attribute):
            continue
        end = offsets[node.end_lineno-1] + node.end_col_offset
        if node.func.attr == "cuda" and not node.args and not node.keywords:
            if data[end-7:end] == b".cuda()":
                yield end-7, end, ".to('cpu')"


def _syntax_edits(data: bytes, line: int):
    lines = data.splitlines(keepends=True)
    if not 1 <= line <= len(lines):
        return
    content = lines[line-1].rstrip()
    pos = sum(map(len, lines[:line-1])) + len(content)
    # A missing block delimiter must be independently confirmed by the parser.
    try:
        ast.parse(data.decode("utf-8"))
    except SyntaxError as exc:
        if (exc.lineno == line and exc.msg == "expected ':'" and b"#" not in content
                and re.match(rb"\s*(?:if|elif|else|for|while|def|class|with|try|except|finally)\b", content)):
            yield pos, pos, ":"
            return
    else:
        return
    for quote in (b'"', b"'"):
        if (content.lstrip().startswith(quote*3) and content.endswith(quote*4)
                and content.count(quote) == 7):
            yield pos-1, pos, ""


def propose_edit(root: Path, request: RunRequest, error: str, category: str):
    """Never read arbitrary paths from a traceback or accept model-supplied diffs."""
    root = root.resolve()
    for filename, line in reversed(_FRAME.findall(error)):
        for prefix in (request.workdir + "/", "/tmp/paper2run-repo/"):
            if filename.startswith(prefix):
                filename = filename[len(prefix):]
                break
        if not re.fullmatch(r"[\w./-]+\.py", filename) or filename.startswith("/"):
            continue
        try:
            parent = checked_directory(root, Path(filename).parent.as_posix())
            path = parent / Path(filename).name
            relative = path.relative_to(root).as_posix()
            if (path.is_symlink() or not path.is_file() or path.resolve() != path
                    or path.stat().st_size > 256 * 1024):
                continue
            data = path.read_bytes()
            for patch in request.patches:
                if patch.path == relative:
                    for start, end, text in patch.replacements:
                        data = data[:start] + text.encode() + data[end:]
            if category == "source_syntax":
                changes = list(_syntax_edits(data, int(line)))
            elif category == "gpu_unavailable" and request.device == "cpu":
                changes = list(_cpu_edits(data))
            else:
                return None
            if not changes or len(changes) > 32:
                return None
            changes.sort(reverse=True)
            updated = data
            for start, end, text in changes:
                updated = updated[:start] + text.encode() + updated[end:]
            ast.parse(updated.decode("utf-8"))
            diff = "".join(difflib.unified_diff(
                data.decode().splitlines(True), updated.decode().splitlines(True),
                fromfile="a/" + relative, tofile="b/" + relative,
            ))
            return SourceEdit(
                path=relative, digest=hashlib.sha256(data).hexdigest(), replacements=changes,
            ), diff
        except (OSError, SyntaxError, ValueError, RecursionError, RuntimeError):
            continue
    return None
