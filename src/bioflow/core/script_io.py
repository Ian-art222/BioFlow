"""Conservative source-only hints. Never import a script or expand its environment."""

from __future__ import annotations

import ast
import posixpath
import re
import warnings
from dataclasses import dataclass

SUFFIXES = {".py", ".r", ".sh", ".bash"}
MAX_PATH = 4096


@dataclass(frozen=True)
class Hint:
    line: int
    role: str
    path: str | None


def _combine(values, *, join=False):
    if not values or any(v is None for v in values):
        return None
    if sum(map(len, values)) > MAX_PATH:
        return None
    return posixpath.join(*values) if join else "".join(values)


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _py_value(node, env, depth=0):
    if depth > 24:
        return None

    def value(child):
        return _py_value(child, env, depth + 1)

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if len(node.value) <= MAX_PATH else None
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        return _combine([value(node.left), value(node.right)], join=isinstance(node.op, ast.Div))
    if isinstance(node, ast.JoinedStr):
        return _combine([value(part) for part in node.values])
    if isinstance(node, ast.FormattedValue) and node.format_spec is None and node.conversion == -1:
        return value(node.value)
    if isinstance(node, ast.Call) and not node.keywords:
        name = _name(node.func)
        if name in {"Path", "PurePath", "PurePosixPath", "str"} or (
            name == "join"
            and isinstance(node.func, ast.Attribute)
            and _name(node.func.value) == "path"
        ):
            return _combine([value(arg) for arg in node.args], join=True)
    return None


_PY_READ = {
    "read_csv",
    "read_table",
    "read_excel",
    "read_json",
    "read_pickle",
    "read_parquet",
    "read_feather",
    "read_hdf",
    "read_fwf",
    "read_html",
    "load",
    "loadtxt",
    "genfromtxt",
    "imread",
}
_PY_WRITE = {
    "to_csv",
    "to_excel",
    "to_json",
    "to_pickle",
    "to_parquet",
    "to_feather",
    "to_hdf",
    "save",
    "savez",
    "savez_compressed",
    "savetxt",
    "savefig",
    "imwrite",
}


def _py_call(call, env):
    func = call.func
    name = _name(func)
    owner = func.value if isinstance(func, ast.Attribute) else None

    def arg(index, *keys):
        for item in call.keywords:
            if item.arg in keys:
                return _py_value(item.value, env)
        return _py_value(call.args[index], env) if index < len(call.args) else None

    if name in {"read_text", "read_bytes", "write_text", "write_bytes"}:
        yield Hint(
            call.lineno, "input" if name.startswith("read") else "output", _py_value(owner, env)
        )
    elif name == "open":
        receiver = _py_value(owner, env)
        index = 0 if receiver is not None else 1
        path = receiver if receiver is not None else arg(0, "file")
        mode = (
            arg(index, "mode")
            if len(call.args) > index or any(k.arg == "mode" for k in call.keywords)
            else "r"
        )
        if not mode or not re.fullmatch(r"[rwax][bt+]*", mode):
            yield Hint(call.lineno, "unknown", None)
            return
        if "r" in mode or "+" in mode:
            yield Hint(call.lineno, "input", path)
        if mode[0] in "wax" or "+" in mode:
            yield Hint(call.lineno, "output", path)
    elif name in _PY_READ | _PY_WRITE:
        if _name(owner) in {"json", "pickle", "yaml"}:
            return  # file handles belong to open()
        path = arg(
            0,
            "filepath_or_buffer",
            "path_or_buf",
            "path",
            "file",
            "fname",
            "io",
            "excel_writer",
            "filename",
        )
        yield Hint(call.lineno, "input" if name in _PY_READ else "output", path)


def _python(source):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(source)
    env = {}
    for statement in tree.body:
        assigned = {
            n.id
            for n in ast.walk(statement)
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))
        }
        simple = isinstance(statement, (ast.Assign, ast.AnnAssign))
        if not simple:
            for key in assigned:
                env.pop(key, None)
        # Do not substitute module variables inside functions with independent scopes.
        scope = (
            {}
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            else env
        )
        for node in ast.walk(statement):
            if isinstance(node, ast.Call):
                yield from _py_call(node, scope)
        if simple:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            value = _py_value(statement.value, env)
            for key in assigned:
                env.pop(key, None)
            for target in targets:
                if isinstance(target, ast.Name):
                    env[target.id] = value


# Tokenise strings and comments before looking for R calls, including multiline calls.
_R_TOKEN = re.compile(r"""#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[\w.]+|<-|==|[^\s]|\n""")
_R_READ = {
    "read.csv",
    "read.csv2",
    "read.table",
    "read.delim",
    "read.delim2",
    "readRDS",
    "readLines",
    "read_csv",
    "read_tsv",
    "read_delim",
    "read_excel",
    "read_xlsx",
    "read_parquet",
    "read_feather",
    "fread",
    "load",
    "source",
}
_R_WRITE = {
    "write.csv",
    "write.csv2",
    "write.table",
    "writeLines",
    "saveRDS",
    "write_csv",
    "write_tsv",
    "write_delim",
    "write.xlsx",
    "write_xlsx",
    "write_parquet",
    "write_feather",
    "fwrite",
}
_R_FIRST = {"ggsave", "pdf", "png", "jpeg", "tiff", "svg", "bmp"}


def _args(tokens):
    parts = []
    depth = start = 0
    for i, t in enumerate(tokens):
        if t in ("(", "[", "{"):
            depth += 1
        elif t in (")", "]", "}"):
            depth -= 1
        elif t == "," and depth == 0:
            parts.append(tokens[start:i])
            start = i + 1
    parts.append(tokens[start:])
    return parts


def _r_value(tokens, env, depth=0):
    if depth > 20 or not tokens:
        return None
    if len(tokens) == 1:
        t = tokens[0]
        if t[0] in ("'", '"') and len(t) > 1 and "\\" not in t:
            return t[1:-1] if len(t) <= MAX_PATH + 2 else None
        return env.get(t)
    if tokens[0] in {"file.path", "paste0"} and tokens[1] == "(" and tokens[-1] == ")":
        return _combine(
            [_r_value(p, env, depth + 1) for p in _args(tokens[2:-1])],
            join=tokens[0] == "file.path",
        )
    return None


def _r(source):
    env = {}
    tokens = []
    lines = []
    level = 0

    def emit():
        if not tokens:
            return
        stack = []
        for i, t in enumerate(tokens):
            if t == "(":
                stack.append(i)
            elif t == ")" and stack:
                start = stack.pop()
                if not start:
                    continue
                name = tokens[start - 1]
                if name not in _R_READ | _R_WRITE | _R_FIRST | {"save"}:
                    continue
                args = _args(tokens[start + 1 : i])
                index = 1 if name in _R_WRITE else 0
                target = args[index] if index < len(args) and name != "save" else []
                for part in args:
                    if (
                        len(part) > 1
                        and part[1] == "="
                        and part[0]
                        in {"file", "filename", "path", "con", "input", "output", "sink"}
                    ):
                        target = part[2:]
                        break
                yield Hint(
                    lines[start - 1],
                    "input" if name in _R_READ else "output",
                    _r_value(target, env),
                )
        if len(tokens) >= 2 and tokens[1] in {"<-", "="}:
            env[tokens[0]] = _r_value(tokens[2:], env)

    # Scan whole literals, including multiline R layouts. Quoted calls are not code.
    line = 1
    for match in _R_TOKEN.finditer(source):
        t = match.group()
        start_line = line
        line += t.count("\n")
        if t.startswith("#"):
            continue
        if t == "\n" or (t == ";" and not level):
            if not level:
                yield from emit()
                tokens.clear()
                lines.clear()
            continue
        level += (t == "(") - (t == ")")
        if level < 0 or level > 64 or t in ("'", '"'):
            raise ValueError("unsupported syntax")
        tokens.append(t)
        lines.append(start_line)
    if tokens and not level:
        yield from emit()
    if level:
        raise ValueError("incomplete call")


_SHELL_TOKEN = re.compile(
    r"""\d*[<>]&\d+|\d*>>?|\d*<<?|(?:'[^']*'|"(?:\\.|[^"\\])*"|\$\([^)]*\)|\\.|[^\s'"\\;|&<>])+|[;|&]"""
)
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def _sh_value(word, env):
    if word.startswith("'") and word.endswith("'") and word.count("'") == 2:
        return word[1:-1]
    if any(c in word for c in ("'", "\\", "*", "?", "[", "~", chr(96))):
        return None
    pieces = []
    start = 0
    for match in _VAR.finditer(word):
        pieces.extend([word[start : match.start()], env.get(match[1] or match[2])])
        start = match.end()
    pieces.append(word[start:])
    result = _combine(pieces)
    return result.replace('"', "") if result and "$" not in result else None


def _shell(source):
    env = {}
    for line, row in enumerate(source.splitlines(), 1):
        command = None
        role = None
        if len(row) > 16384:
            raise ValueError("unsupported command length")
        for word in _SHELL_TOKEN.findall(row):
            if word.startswith("#"):
                break
            if re.fullmatch(r"\d*[<>]&\d+", word):
                continue
            if word.lstrip("0123456789") == "<<":
                yield Hint(line, "input", None)
                return  # do not treat here-document text as commands
            if word in {";", "|", "&"}:
                command = role = None
            elif word.lstrip("0123456789") in {"<", ">", ">>"}:
                role = "input" if word.endswith("<") else "output"
            elif command and word in {"--input", "--output"}:
                role = word[2:]
            elif command and word.startswith(("--input=", "--output=")):
                key, value = word.split("=", 1)
                yield Hint(line, key[2:], _sh_value(value, env))
            elif role:
                yield Hint(line, role, _sh_value(word, env))
                role = None
            elif command is None and re.match(r"^\w+=", word):
                name, value = word.split("=", 1)
                env[name] = _sh_value(value, env)
            elif command is None:
                command = word
            elif command in {"cat", "source", "."} and not word.startswith("-"):
                yield Hint(line, "input", _sh_value(word, env))
                if command != "cat":
                    command = ""


def infer_io(suffix: str, source: str) -> list[Hint]:
    parser = {".py": _python, ".r": _r, ".sh": _shell, ".bash": _shell}[suffix.lower()]
    return sorted(set(parser(source)), key=lambda i: (i.line, i.role, i.path or ""))
