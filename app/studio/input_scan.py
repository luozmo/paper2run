"""Bounded, non-executing interpretation of dataset reads in a Python entry point."""

from __future__ import annotations

import ast
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

DATA_EXTENSIONS = {
    ".csv",
    ".tsv",
    ".tab",
    ".txt",
    ".data",
    ".dat",
    ".json",
    ".jsonl",
    ".npy",
    ".npz",
    ".gz",
    ".pkl",
    ".pickle",
    ".mat",
    ".parquet",
    ".arrow",
    ".arff",
    ".h5",
    ".hdf5",
    ".bin",
    ".pt",
    ".feather",
    ".xlsx",
    ".xls",
    ".zip",
    ".train",
    ".test",
    ".valid",
    ".tfrecord",
    ".idx",
    ".bz2",
    ".xz",
    ".xml",
    ".jpg",
    ".png",
    ".wav",
    ".rds",
    ".fasta",
    ".libsvm",
    ".svm",
}
READERS = {
    "read_csv",
    "read_table",
    "read_json",
    "read_excel",
    "read_parquet",
    "read_feather",
    "load",
    "loadtxt",
    "genfromtxt",
    "loadmat",
    "read_pickle",
    "read_hdf",
    "fromfile",
    "read_fwf",
    "load_csv",
    "read_text",
    "read_bytes",
    "readlines",
    "File",
    "open",
    "load_npz",
    "read_sqlite",
    "open_dataset",
    "read_excel_file",
    "read_data",
    "read_graph",
}
WRITERS = {
    "savetxt",
    "save",
    "savez",
    "to_csv",
    "write_text",
    "write_bytes",
    "to_parquet",
    "dump",
}
GENERATOR = re.compile(
    r"(?i)\b(?:make_(?:classification|regression|blobs|moons|circles)|generate_(?:data|dataset|samples|synthetic)|create_synthetic_data|synthetic_dataset)\b"
)
SENSITIVE = re.compile(
    r"(?i)(?:^|/)(?:\.|id_rsa|credential|secrets?|api[_-]?key|token\.|password)|\.(?:pem|key|pfx)$"
)


def local_file(root: Path, name: str) -> Path | None:
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 550
        or ":" in name
        or "\0" in name
    ):
        return None
    pieces = name.replace("\\", "/").split("/")
    if any(
        p in ("", ".", "..") or p.endswith((" ", ".")) for p in pieces
    ) or SENSITIVE.search("/".join(pieces)):
        return None
    path = root.joinpath(*pieces)
    try:
        return (
            path
            if path.resolve() == path.absolute()
            and path.resolve().is_relative_to(root.resolve())
            else None
        )
    except (ValueError, OSError, RuntimeError):
        return None


def _name(expr):
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return _name(expr.value) + "." + expr.attr
    return ""


def _command(command):
    args = {}
    for i, token in enumerate(command):
        if token.startswith("--"):
            key, _, value = token[2:].partition("=")
            if (
                not value
                and i + 1 < len(command)
                and not command[i + 1].startswith("-")
            ):
                value = command[i + 1]
            if value:
                args[key.replace("-", "_")] = value
    return args


@dataclass
class Reads:
    paths: dict[str, str] = field(default_factory=dict)
    generated: set[str] = field(default_factory=set)
    consumed: set[str] = field(default_factory=set)
    scripts: dict[str, str] = field(default_factory=dict)
    unknown: bool = False
    unresolved: set[str] = field(default_factory=set)
    configs: dict[str, str] = field(default_factory=dict)
    synthetic: bool = False
    explicit_splits: set[str] = field(default_factory=set)
    blocked: bool = False
    writable: bool = False
    documented: list[str] = field(default_factory=list)
    versions: set[str] = field(default_factory=set)
    source_urls: set[str] = field(default_factory=set)
    expected_columns: dict[str, list[str]] = field(default_factory=dict)
    directory_reads: set[str] = field(default_factory=set)


class _Scanner:
    def __init__(self, root, cwd, args, workdir, output):
        self.root = root
        self.cwd = cwd
        self.args = args
        self.workdir = workdir.rstrip("/")
        self.out = output
        self.visited = set()
        self.functions = {}
        self.returning = set()
        self.steps = 0
        self.calls = set()

    def _path(self, text):
        if not isinstance(text, str) or not text or len(text) > 700:
            return None
        text = text.replace("\\", "/")
        if text.startswith(self.workdir + "/"):
            text = "/repo/" + text[len(self.workdir) + 1 :]
        p = posixpath.normpath(posixpath.join("/repo", self.cwd, text))
        if p.startswith("/repo/"):
            return p[6:]
        if p.startswith("/datasets/"):
            return p
        return None

    def value(self, node, scope, depth=0):
        self.steps += 1
        if depth > 14 or self.steps > 45000:
            return None
        val = lambda child: self.value(child, scope, depth + 1)
        if isinstance(node, ast.Constant) and isinstance(
            node.value, (str, int, float, bool)
        ):
            if isinstance(node.value, str) and len(node.value) > 1200:
                return None
            return node.value
        if isinstance(node, ast.Name):
            return scope.get(node.id)
        if isinstance(node, ast.Attribute):
            key = _name(node)
            if key in scope:
                return scope[key]
            if node.attr == "parent":
                base = val(node.value)
                return posixpath.dirname(base) if isinstance(base, str) else None
            if key.startswith(("args.", "opt.", "options.", "cfg.", "config.")):
                return self.args.get(node.attr, scope.get("args." + node.attr))
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and len(node.elts) <= 64:
            return tuple(val(child) for child in node.elts)
        if isinstance(node, ast.Dict) and len(node.keys) <= 64:
            return {
                key: val(v)
                for k, v in zip(node.keys, node.values)
                if isinstance(key := val(k), (str, int))
            }
        if isinstance(node, ast.Subscript):
            arg, sub = val(node.value), val(node.slice)
            if isinstance(arg, (tuple, dict, str)) and isinstance(sub, (int, str)):
                try:
                    return arg[sub]
                except (IndexError, TypeError, KeyError):
                    return None
        if isinstance(node, ast.BinOp):
            left, right = val(node.left), val(node.right)
            if (
                isinstance(left, str)
                and isinstance(right, str)
                and len(left) + len(right) <= 1200
            ):
                if isinstance(node.op, ast.Add):
                    return left + right
                if isinstance(node.op, ast.Div):
                    return posixpath.join(left, right)
            if isinstance(node.op, ast.Mod) and isinstance(left, str):
                pieces = right if isinstance(right, tuple) else (right,)
                if len(pieces) == left.count("%s") and all(
                    isinstance(p, (str, int)) for p in pieces
                ):
                    for p in pieces:
                        left = left.replace("%s", str(p), 1)
                    return left[:1200]
        if isinstance(node, ast.JoinedStr):
            if any(isinstance(p, ast.FormattedValue) and p.format_spec for p in node.values):
                return None
            parts = [
                val(part.value if isinstance(part, ast.FormattedValue) else part)
                for part in node.values
            ]
            if all(isinstance(p, (int, str)) for p in parts):
                return "".join(map(str, parts))[:1200]
        if isinstance(node, ast.IfExp):
            test = val(node.test)
            return val(node.body if test else node.orelse) if test is not None else None
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right = val(node.left), val(node.comparators[0])
            if left is not None and right is not None:
                if isinstance(node.ops[0], ast.Eq):
                    return left == right
                if isinstance(node.ops[0], ast.NotEq):
                    return left != right
        if isinstance(node, ast.Call):
            name = _name(node.func)
            method = name.split(".")[-1]
            if method in self.functions:
                fn, closure = self.functions[method]
                if (
                    id(fn) not in self.returning
                    and len(fn.body) == 1
                    and isinstance(fn.body[0], ast.Return)
                ):
                    self.returning.add(id(fn))
                    try:
                        local = closure.copy()
                        for param, arg in zip(fn.args.args, node.args):
                            local[param.arg] = val(arg)
                        return self.value(fn.body[0].value, local, depth + 1)
                    finally:
                        self.returning.remove(id(fn))
            if method in {
                "Path",
                "PurePath",
                "join",
                "joinpath",
                "str",
                "abspath",
                "dirname",
                "basename",
                "normpath",
                "resolve",
                "format",
                "expanduser",
                "getcwd",
                "getenv",
                "with_name",
                "as_posix",
            }:
                args = [val(v) for v in node.args]
                base = (
                    val(node.func.value)
                    if isinstance(node.func, ast.Attribute)
                    else None
                )
                if method == "getcwd":
                    return posixpath.join("/repo", self.cwd)
                if method == "getenv" and args and args[0] == "PAPER2RUN_DATASET":
                    return "/datasets"
                if method == "str" and args and isinstance(args[0], (str, int)):
                    return str(args[0])
                if method == "format" and isinstance(base, str):
                    args_iter = iter(args)
                    kwargs = {k.arg: val(k.value) for k in node.keywords}

                    def replace(m):
                        token = m[1]
                        part = (
                            next(args_iter, None)
                            if not token
                            else args[int(token)]
                            if token.isdigit() and int(token) < len(args)
                            else kwargs.get(token)
                        )
                        return str(part) if isinstance(part, (str, int)) else m[0]

                    return re.sub(r"\{(\w{0,15})\}", replace, base)[:1200]
                if method == "joinpath":
                    args.insert(0, base)
                if not all(isinstance(a, str) for a in args):
                    return None
                if method in {"join", "joinpath", "Path", "PurePath"}:
                    return posixpath.join(*args)[:1200] if args else "."
                if method == "dirname" and args:
                    return posixpath.dirname(args[0])
                if method == "basename" and args:
                    return posixpath.basename(args[0])
                if method == "with_name" and args and isinstance(base, str):
                    return posixpath.join(posixpath.dirname(base), args[0])
                if method in {
                    "abspath",
                    "resolve",
                    "normpath",
                    "expanduser",
                    "as_posix",
                }:
                    path = args[0] if args else base
                    if isinstance(path, str):
                        return (
                            posixpath.normpath(posixpath.join("/repo", self.cwd, path))
                            if method in ("abspath", "resolve")
                            else posixpath.normpath(path)
                        )
        return None

    def _record(self, value, reader, write=False):
        if not isinstance(value, str) or not value or "{" in value:
            if not write:
                self.out.unknown = True
            return
        if value.startswith(("https://", "http://")):
            self.out.unknown = True
            self.out.source_urls.add(value)
            return
        path = self._path(value)
        if not path:
            if not write and value != "/datasets":
                self.out.blocked = True
            return
        if path.endswith(
            (".py", ".md", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".log")
        ):
            return
        if not local_file(self.root, path.removeprefix("/datasets/")):
            if not write:
                self.out.blocked = True
            return
        if write:
            self.out.generated.add(path)
            self.out.writable = True
        else:
            if path not in self.out.generated:
                self.out.paths[path] = reader
            else:
                self.out.consumed.add(path)
            role = re.search(
                r"(?:^|[/._-])(train(?:ing)?|test(?:ing)?|val(?:id(?:ation)?)?|dev)(?=[/._-]|$)",
                path,
                re.I,
            )
            if role:
                self.out.explicit_splits.add(role[1].lower())

    def call(self, node, scope, depth):
        name = _name(node.func)
        method = name.split(".")[-1]
        kwargs = {k.arg: self.value(k.value, scope) for k in node.keywords}
        target = node.args[0] if node.args else None
        first = self.value(target, scope)
        if (
            method == "add_argument"
            and isinstance(first, str)
            and first.startswith("--")
        ):
            key = kwargs.get("dest") or first[2:].replace("-", "_")
            if isinstance(key, str):
                scope["args." + key] = self.args.get(key, kwargs.get("default"))
        if method in (
            "read_text",
            "read_bytes",
            "write_text",
            "write_bytes",
        ) and isinstance(node.func, ast.Attribute):
            first = self.value(node.func.value, scope)
        if method == "open":
            mode = (
                self.value(node.args[1], scope)
                if len(node.args) > 1
                else kwargs.get("mode", "r")
            )
            if isinstance(node.func, ast.Attribute) and (
                first is None or first in ("r", "rb", "w", "wb", "a")
            ):
                base = self.value(node.func.value, scope)
                if isinstance(base, str):
                    mode = first or mode
                    first = base
            self._record(
                first,
                method,
                isinstance(mode, str) and mode.startswith(("w", "a", "x")),
            )
        elif method in ("glob", "rglob", "listdir", "iterdir"):
            pattern = first or "."
            if isinstance(node.func, ast.Attribute) and method != "listdir":
                base = self.value(node.func.value, scope)
                if isinstance(base, str):
                    pattern = posixpath.join(base, str(pattern))
            if isinstance(pattern, str) and (path := self._path(pattern)):
                self.out.directory_reads.add(path)
        elif method in WRITERS and method not in self.functions:
            self._record(first, method, True)
        elif method in READERS and method not in self.functions:
            if first is None:
                first = next(
                    (
                        kwargs[k]
                        for k in (
                            "path",
                            "filepath_or_buffer",
                            "fname",
                            "file",
                            "filename",
                            "path_or_buf",
                        )
                        if k in kwargs
                    ),
                    None,
                )
            if isinstance(target, ast.Call) and _name(target.func).endswith("open"):
                return
            self._record(first, method)
            columns = kwargs.get("usecols")
            if (
                isinstance(columns, tuple)
                and all(isinstance(c, str) for c in columns)
                and (p := self._path(first))
            ):
                self.out.expected_columns[p] = list(columns)
        if method in READERS and self.out.unknown:
            self.out.unresolved.add(f"{scope['__file__']}:{node.lineno}")
        if GENERATOR.fullmatch(method) and method not in self.functions:
            self.out.synthetic = True
        if method in self.functions and (depth >= 7 or len(self.calls) >= 100):
            self.out.unknown = True
        if method in self.functions and depth < 7:
            definition, closure = self.functions[method]
            args = [self.value(a, scope) for a in node.args]
            key = (id(definition), tuple(str(p)[:100] for p in args), str(kwargs)[:120])
            if key not in self.calls and len(self.calls) < 100:
                self.calls.add(key)
                inner = closure.copy()
                params = [p.arg for p in definition.args.args]
                if params and params[0] in ("self", "cls"):
                    params = params[1:]
                for param_name, default in zip(
                    reversed(params), reversed(definition.args.defaults)
                ):
                    inner[param_name] = self.value(default, inner)
                inner.update(dict(zip(params, args)))
                inner.update(kwargs)
                self.block(definition.body, inner, depth + 1)

    def block(self, nodes, scope, depth):
        if depth > 12:
            self.out.unknown = True
            return
        for statement in nodes:
            self.steps += 1
            if self.steps > 45000:
                self.out.unknown = True
                return
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions[statement.name] = (statement, scope)
            elif isinstance(statement, ast.ClassDef):
                self.block(statement.body, scope.copy(), depth + 1)
                for item in statement.body:
                    if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                        self.functions[statement.name] = (item, scope)
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                packages = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                )
                for package in packages:
                    relative = package.replace(".", "/")
                    for prefix in (
                        posixpath.dirname(scope["__file__"]),
                        posixpath.join("/repo", self.cwd),
                        "/repo",
                    ):
                        found = False
                        for suffix in (".py", "/__init__.py"):
                            if self.module(
                                posixpath.join(prefix, relative + suffix),
                                depth + 1,
                                False,
                            ):
                                found = True
                                break
                        if found:
                            break
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.asname and alias.name in self.functions:
                            self.functions[alias.asname] = self.functions[alias.name]
                continue
            if isinstance(node, ast.If):
                test = self.value(node.test, scope)
                previous = self.out.generated.copy()
                if test is not False:
                    self.block(node.body, scope if test else scope.copy(), depth + 1)
                if test is not None and not test:
                    self.out.generated = previous
                if test is None:
                    self.out.generated = previous
                if test is not True:
                    self.block(node.orelse, scope.copy(), depth + 1)
                if test is None:
                    self.out.generated = previous
                continue
            if isinstance(node, ast.For):
                values = self.value(node.iter, scope)
                if isinstance(values, tuple) and isinstance(node.target, ast.Name):
                    for item in values[:64]:
                        self.block(
                            node.body, {**scope, node.target.id: item}, depth + 1
                        )
                else:
                    self.block(node.body, scope.copy(), depth + 1)
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                value = self.value(node.value, scope)
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                for target in targets:
                    if isinstance(target, (ast.Name, ast.Attribute)):
                        scope[_name(target)] = value
            if isinstance(node, (ast.With, ast.Try, ast.While)):
                if isinstance(node, ast.With):
                    for item in node.items:
                        for call in ast.walk(item.context_expr):
                            if isinstance(call, ast.Call):
                                self.call(call, scope, depth)
                self.block(node.body, scope, depth + 1)
                continue
            for call in ast.walk(node):
                if isinstance(call, ast.Call):
                    self.call(call, scope, depth)

    def module(self, virtual, depth, main):
        if depth > 10 or len(self.visited) >= 40:
            self.out.unknown = True
            return False
        name = posixpath.normpath(virtual)
        if not name.startswith("/repo/"):
            return False
        relative = name[6:]
        if relative in self.visited:
            return True
        source = local_file(self.root, relative)
        if not source or not source.is_file():
            return False
        self.visited.add(relative)
        try:
            if source.stat().st_size > 600000:
                self.out.unknown = True
                return False
            text = source.read_text(encoding="utf-8-sig")
            tree = ast.parse(text)
            self.out.scripts[relative] = text
            scope = {"__file__": name, "__name__": "__main__" if main else "module"}
            self.block(tree.body, scope, depth)
            return True
        except (
            SyntaxError,
            UnicodeError,
            ValueError,
            RecursionError,
            MemoryError,
            OSError,
        ):
            self.out.unknown = True
            return False


def inspect_inputs(repo, command, subdir=".", workdir="/work", before=(), *, scanner_type=_Scanner):
    out = Reads()
    cwd = posixpath.normpath((subdir or ".").replace("\\", "/"))
    if cwd.startswith(("/", "..")) or ":" in cwd:
        out.blocked = True
        return out
    for argv in [*before, command]:
        if not argv:
            continue
        scanner = scanner_type(repo, cwd, _command(argv), workdir, out)
        tail = argv[1:]
        while tail and tail[0] in ("-B", "-u"):
            tail = tail[1:]
        if not tail:
            continue
        if tail[0] == "-m" and len(tail) > 1:
            module = tail[1].replace(".", "/")
            scripts = [module + ".py", module + "/__main__.py"]
        else:
            scripts = [tail[0]]
        for name in scripts:
            if scanner.module(posixpath.join("/repo", cwd, name), 0, True):
                break
        else:
            out.unknown = True
    for pattern in out.directory_reads:
        if pattern.startswith("/") or ".." in pattern or "**" in pattern:
            out.unknown = True
            continue
        path = local_file(repo, pattern)
        if not path:
            out.unknown = True
            continue
        folder = path.parent if "*" in path.name else path
        if not folder.is_dir():
            out.unknown = True
            continue
        from itertools import islice

        files = list(islice(folder.glob(path.name if "*" in path.name else "*"), 257))
        if len(files) > 256 or not files:
            out.unknown = True
            continue
        for file in sorted(files):
            relative = file.relative_to(repo).as_posix()
            if (
                local_file(repo, relative)
                and file.is_file()
                and file.suffix.lower() in DATA_EXTENSIONS
            ):
                out.paths.setdefault(relative, "directory")
    return out
