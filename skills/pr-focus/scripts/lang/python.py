"""The Python adapter. It reads source with `ast`, and counts every way one file uses another: an import, and a path
to a repository script handed to a loader such as `importlib.util.spec_from_file_location` or `subprocess`."""
import ast
import io
import os
import re
import tokenize
from collections import defaultdict
from functools import lru_cache

EXTENSIONS = (".py",)
LANGS = ("python",)
PACKAGE_LAYERS = False   # a band is a directory, since a Python package name says nothing about layers
TEST_NAME = re.compile(r"(^|/)(test_[^/]*|test-[^/]*|[^/]*_test|[^/]*-fixtures|conftest)\.py$")


def is_test(path):
    return bool(TEST_NAME.search(path))


def rel_dir(directory):
    return directory


def indent(line):
    return len(line) - len(line.lstrip())


def _parse_file(text):
    """The syntax tree, or None for a file this interpreter cannot parse."""
    try:
        return ast.parse(text.lstrip("\ufeff"))   # Python itself runs a file that opens with a byte order mark
    except (SyntaxError, ValueError):
        return None


# Only the excerpts cache their trees, which are many times the size of the source, so the scan of all files keeps none
_parse = lru_cache(maxsize=32)(_parse_file)


def _tree(lines):
    return _parse("\n".join(lines))


# --- edges ---------------------------------------------------------------------
LOADERS = re.compile(r"(^|\.)(spec_from_file_location|run_path|SourceFileLoader)$")
RUNNERS = re.compile(r"^(subprocess\.\w+|os\.(system|popen|exec\w+|spawn\w+)|exec)$")


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _bases(path):
    """The directories an import may be rooted in: the file's own, each one above it, and a `src` beside them."""
    parts = path.split("/")[:-1]
    out = []
    for i in range(len(parts), -1, -1):
        base = "/".join(parts[:i])
        out += [base, f"{base}/src".lstrip("/")]
    return out


def _module_file(base, dotted, files):
    stem = "/".join(x for x in [base, dotted.replace(".", "/")] if x)
    return next((c for c in (f"{stem}.py", f"{stem}/__init__.py") if c in files), None)


def _imported(path, node, files, by_module, on_sys_path):
    """[(file, name)] for one import statement."""
    def find(dotted, level):
        if level:
            parts = path.split("/")[:-1]
            if level - 1 > len(parts):
                return None
            return _module_file("/".join(parts[:len(parts) - level + 1]), dotted, files)
        found = next((f for b in _bases(path) if (f := _module_file(b, dotted, files))), None)
        if found or not on_sys_path:
            return found
        # A script that edits sys.path imports from a directory the scan cannot read, so a name only one file has decides
        same = by_module.get(dotted, ())
        return same[0] if len(same) == 1 else None

    out = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            if f := find(alias.name, 0):
                out.append((f, alias.name.rsplit(".", 1)[-1]))
        return out
    module = node.module or ""
    for alias in node.names:
        submodule = find(f"{module}.{alias.name}".lstrip("."), node.level)
        if submodule:
            out.append((submodule, alias.name))
        elif f := find(module, node.level):
            out.append((f, alias.name))
    return out


def _literal_paths(tree):
    """[(path, built)] for the Python files that string literals spell, whole or as the last arguments of a join. `built`
    says the literal is put onto a directory, as in os.path.join(SHARED, "x.py")."""
    used, out = set(), []

    def text(node):
        if isinstance(node, ast.JoinedStr) and node.values:
            # The part of f"{HERE}/x.py" after the last field
            return (text(node.values[-1]) or "").lstrip("/") or None
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None

    def after_directory(node):
        """Whether an f-string puts a path under a directory it does not spell, as in f"{SHARED}/x.py"."""
        return (isinstance(node, ast.JoinedStr) and len(node.values) > 1 and isinstance(node.values[-2], ast.FormattedValue)
                and str(getattr(node.values[-1], "value", "")).startswith("/"))

    def tail(parts):
        found = []
        for node in reversed(parts):
            if text(node) is None:
                break
            found.append(node)
        return found[::-1]

    def divided(node):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return divided(node.left) + [node.right]
        return [node]

    for node in ast.walk(tree):   # breadth first, so a whole join is seen before its parts
        joins = isinstance(node, ast.Call) and _dotted(node.func).rsplit(".", 1)[-1] in ("join", "joinpath", "Path")
        if isinstance(node, (ast.Call, ast.Tuple)):
            args = node.args if isinstance(node, ast.Call) else node.elts
            parts = tail(args)
            # Another call or a tuple spells a path only under a root it names first, as in f(root, "scripts", "x.py").
            # Without one the strings are separate arguments, as in ("python3", "x.py").
            before = args[:len(args) - len(parts)]
            if not joins and (not before or any(_dotted(n) == "sys.executable" for n in before)):
                continue
            if any(text(p).endswith(".py") for p in parts[:-1]):
                continue   # several files, not the parts of one path
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts = tail(divided(node))
        elif isinstance(node, (ast.Constant, ast.JoinedStr)):
            parts = [node]
        else:
            continue
        if not parts or any(id(p) in used for p in parts) or not all(isinstance(text(p), str) for p in parts):
            continue
        used.update(id(p) for p in parts)
        joined = "/".join(text(p) for p in parts)
        if joined.endswith(".py") and not re.search(r"\s", joined):
            built = joins or isinstance(node, ast.BinOp) or after_directory(parts[0])
            out.append((joined, built))
    return out


def _run_modules(tree):
    """The modules an argument list runs with `-m`."""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            values = [getattr(e, "value", None) for e in node.elts]
            python = False   # `git commit -m` takes a message, so only an interpreter before the flag makes it a module
            for i, element in enumerate(node.elts[:-1]):
                python = python or _dotted(element) == "sys.executable" or bool(re.search("python", ast.unparse(element), re.I))
                if python and values[i] == "-m" and isinstance(values[i + 1], str):
                    out.append(values[i + 1])
    return out


def _script_file(path, literal, files, built):
    """The repository file a path literal names: beside the file that says it, else the one with that ending nearest to it."""
    here = os.path.dirname(path)
    near = os.path.normpath(os.path.join(here, literal))
    if near in files:
        return near
    tail = re.sub(r"^(\.\.?/)+", "", os.path.normpath(literal))
    if "/" not in tail and not built:
        return None   # a bare name on its own says nothing about a file elsewhere
    found = [f for f in files if f == tail or f.endswith("/" + tail)]
    if not found:
        return None
    shared = {f: len(os.path.commonprefix([here.split("/"), f.split("/")])) for f in found}
    best = [f for f in found if shared[f] == max(shared.values())]
    return best[0] if len(best) == 1 else None


def _top_names(tree):
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def edges(src, files):
    """Declarations and uses across the main files, in the shape the JVM adapter gives. Python has no calls through ports.
    `unresolved` lists the files that load code by a path the scan cannot read."""
    known = set(files)
    by_module = defaultdict(list)
    for f in files:
        by_module[os.path.basename(f)[:-3]].append(f)
    decl, pkg, uses, unresolved, unparsed = {}, {}, defaultdict(dict), [], []
    for a in files:
        text = "\n".join(src.lines(a))
        tree = _parse_file(text)
        pkg[a] = os.path.dirname(a).replace("/", ".")
        decl[a] = set() if tree is None else _top_names(tree)
        if tree is None:
            unparsed.append(a)
            continue

        def add(b, name):
            if b != a and name not in uses[a].setdefault(b, []):
                uses[a][b].append(name)

        calls = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for b, name in _imported(a, node, known, by_module, "sys.path" in text):
                    add(b, name)
            elif isinstance(node, ast.Call):
                calls.append(_dotted(node.func))
        loads = any(LOADERS.search(c) for c in calls)
        if not loads and not any(RUNNERS.match(c) for c in calls):
            continue
        found = [b for literal, built in _literal_paths(tree) if (b := _script_file(a, literal, known, built))]
        found += [b for dotted in _run_modules(tree) if (b := next((f for base in _bases(a) if (f := _module_file(base, dotted, known))), None))]
        for b in found:
            add(b, os.path.basename(b))
        if loads and not found:
            unresolved.append(a)
    return dict(declares=decl, package=pkg, supertypes={f: {} for f in files}, interfaces={f: set() for f in files}, uses=uses,
                injected=lambda x, y: False, unresolved=unresolved, unparsed=unparsed)


# --- excerpts ------------------------------------------------------------------
DECLARATION = re.compile(r"^\s*(?:(?:async\s+)?def|class)\s+\w|^[A-Za-z_]\w*\s*(?::[^=]+)?=(?!=)")


def is_declaration(line):
    return bool(DECLARATION.match(line))


def _statement_at(tree, line):
    """The statement that starts on a line, or the one whose decorator does."""
    if tree is None:
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt) and (node.lineno == line or any(d.lineno == line for d in getattr(node, "decorator_list", ()))):
            return node
    return None


def _first_line(lines, line):
    """A statement's first line, taken up over its decorators and comments."""
    s = line
    while s > 1 and lines[s - 2].strip().startswith(("#", "@")):
        s -= 1
    return s


def block(lines, start):
    """From a statement up over its decorators and comments, down to its last line. A line that starts no statement takes
    the deeper lines below it."""
    node = _statement_at(_tree(lines), start)
    if node:
        first = min([d.lineno for d in getattr(node, "decorator_list", ())] + [start])
        return _first_line(lines, first), node.end_lineno
    base, last = indent(lines[start - 1]), start
    for i in range(start + 1, len(lines) + 1):
        if lines[i - 1].strip():
            if indent(lines[i - 1]) <= base:
                break
            last = i
    return _first_line(lines, start), last


def declarations_after_first(lines, s, e):
    """Lines in s to e where a function or class starts at the indentation of the one the range opens with, after it."""
    found = [i for i in range(s, e + 1) if re.match(r"\s*(?:(?:async\s+)?def|class)\s+\w", lines[i - 1])]
    code = [i for i in range(s, e + 1) if lines[i - 1].strip() and not lines[i - 1].strip().startswith(("#", "@"))]
    if not found or code[0] != found[0]:
        return []
    return [i for i in found[1:] if indent(lines[i - 1]) == indent(lines[found[0] - 1])]


# --- doc comments ---------------------------------------------------------------
def declarations(lines):
    """[dict(name, line, start, end, type)] for the functions, classes and values of a module and of its classes."""
    tree, out = _tree(lines), []

    def walk(body):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = node.name
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                if not isinstance(target, ast.Name):
                    continue
                name = target.id
            else:
                walk([c for c in ast.iter_child_nodes(node) if isinstance(c, ast.stmt)])
                continue
            first = min([d.lineno for d in getattr(node, "decorator_list", ())] + [node.lineno])
            out.append(dict(name=name, line=node.lineno, start=_first_line(lines, first), end=node.end_lineno,
                            type=isinstance(node, ast.ClassDef)))
            if isinstance(node, ast.ClassDef):
                walk(node.body)

    if tree is not None:
        if _is_docstring(tree.body[:1]):
            doc = tree.body[0]
            out.append(dict(name="module", line=doc.lineno, start=doc.lineno, end=doc.end_lineno, type=False))
        walk(tree.body)
    return out


def _is_docstring(body):
    return bool(body) and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0].value, "value", None), str)


def body_end(lines, start):
    return block(lines, start)[1]


def doc_comment(lines, d):
    """The line numbers of a declaration's docstring, which sits below it, else of the comment above it."""
    node = _statement_at(_tree(lines), d["line"])
    body = [node] if _is_docstring([node]) else getattr(node, "body", None)
    if _is_docstring(body):
        return list(range(body[0].lineno, body[0].end_lineno + 1))
    return [i for i in range(d["start"], d["line"]) if lines[i - 1].strip().startswith("#")]


@lru_cache(maxsize=4096)
def _comments(text):
    """{line: comment}, read by the tokenizer, which knows a `#` inside a string from a comment."""
    found = {}
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                found[token.start[0]] = token.string
    except (tokenize.TokenError, SyntaxError):
        pass
    return found


def comment_at(lines, i):
    return _comments("\n".join(lines)).get(i)


def words(line):
    """A comment or docstring line without its marks."""
    t = re.sub(r"^(#+|[rbuRBU]?(\"\"\"|'''))", "", line.strip())
    return " ".join(re.sub(r"(\"\"\"|''')$", "", t).split())


# --- callers -------------------------------------------------------------------
TYPE_LINE = re.compile(r"class\s")
NOT_CODE = ("import ", "from ", "#", '"""', "'''")
NO_SYMBOL = ("#", "@")
FUN = re.compile(r"^(\s*)(?:async\s+)?def\s+(\w+)\s*\(")


def fun(path, text):
    m = FUN.match(text)
    return (len(m.group(1)), m.group(2)) if m else None


def val(path, text):
    return None


def lam(path, text):
    return None


def supertypes(text, cls, language):
    return []


def is_private(line):
    return False


def is_top_level(path, line):
    return indent(line) == 0


def imports_member(text, sym):
    return re.search(rf"^\s*from\s+\S+\s+import\s+.*\b{re.escape(sym)}\b", text, re.M)


def declaration_of_symbol(sym):
    return re.compile(rf"\b(?:def|class)\s+{re.escape(sym)}\b")


def defines(path, line, sym):
    return bool(re.match(rf"\s*(?:(?:async\s+)?def|class)\s+{re.escape(sym)}\b|{re.escape(sym)}\s*(?::[^=]+)?=(?!=)", line))


def strip_line(line):
    return re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", '""', line).split("#", 1)[0]


def code_lines(lines):
    """The lines with strings and comments blanked, so prose in a docstring is not read as a call."""
    out = [list(line) for line in lines]
    prose = {tokenize.STRING, tokenize.COMMENT, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}
    try:
        for token in tokenize.generate_tokens(io.StringIO("\n".join(lines)).readline):
            if token.type in prose:
                (a, i), (b, j) = token.start, token.end
                for n in range(a, b + 1):
                    row = out[n - 1]
                    for k in range(i if n == a else 0, min(j if n == b else len(row), len(row))):
                        row[k] = " "
    except (tokenize.TokenError, SyntaxError):
        return [strip_line(line) for line in lines]
    return ["".join(row) for row in out]


def entry_of(lines, fun_line):
    return None


def opens_on_function(text):
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(NO_SYMBOL):
            continue
        return bool(FUN.match(line))
    return False
