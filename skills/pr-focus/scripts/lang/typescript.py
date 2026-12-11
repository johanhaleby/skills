"""The TypeScript adapter, JavaScript included. Regex based over text whose comments and strings are blanked out, so a
brace or a keyword inside them is not read as code. A use is an import, re-export or require of a repository file."""
import json
import os
import re
from collections import defaultdict
from functools import lru_cache

EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
LANGS = ("typescript", "javascript")
PACKAGE_LAYERS = False
TEST_NAME = re.compile(r"(\.(test|spec)\.[cm]?[jt]sx?$)|((^|/)__tests__/)")
REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^") | {""}
WORD_BEFORE = re.compile(r"(?<![\w$.])(return|typeof|case|throw|yield|await|else|in|of|from|import|default|do|void|delete|new)\s*$")


def is_test(path):
    return bool(TEST_NAME.search(path))


def rel_dir(directory):
    return directory


def indent(line):
    return len(line) - len(line.lstrip())


# --- the lexer -----------------------------------------------------------------
@lru_cache(maxsize=4096)
def _lex(text):
    """(code, comments, uncommented): the text with comment and string contents blanked, line for line, {line: comment},
    and the text with only the comments blanked."""
    out, comments, kept = list(text), {}, list(text)
    i, n, line, last = 0, len(text), 1, ""
    templates = []   # the brace depth at which each open `${` of a template literal closes
    depth = 0
    if text.startswith("\ufeff"):
        out[0] = kept[0] = " "   # a byte order mark is no code
        i = 1

    def blank(a, b, where=out):
        for k in range(a, b):
            if where[k] != "\n":
                where[k] = " "

    def template(k):
        """Blanks a template literal from k, up to its closing backtick or the next `${`."""
        j = k
        while j < n and text[j] != "`" and not text.startswith("${", j):
            j += 2 if text[j] == "\\" else 1
        blank(k, min(j, n))
        if text.startswith("${", j):
            templates.append(depth)
            return j + 2
        return j + 1

    while i < n:
        ch, start = text[i], i
        if text.startswith("//", i) or text.startswith("/*", i):
            if text[i + 1] == "/":
                end = text.find("\n", i)
                end = n if end < 0 else end
            else:
                end = text.find("*/", i + 2)
                end = n if end < 0 else end + 2
            for k, part in enumerate(text[i:end].split("\n")):
                if part.strip():
                    comments[line + k] = part.strip()
            blank(i, end)
            blank(i, end, kept)
            i = end
        elif ch in "\"'" and i and (text[i - 1].isalnum()) and not WORD_BEFORE.search(text[max(0, i - 12):i]):
            last, i = "a", i + 1   # an apostrophe in JSX text, as in Today's
        elif ch in "\"'" or ch == "/" and text[i + 1:i + 2] != ">" and (last in REGEX_BEFORE or WORD_BEFORE.search(text[max(0, i - 12):i])):
            j, in_class = i + 1, False
            while j < n and text[j] != "\n" and (text[j] != ch or in_class):
                if ch == "/" and text[j] in "[]":
                    in_class = text[j] == "["
                j += 2 if text[j] == "\\" else 1
            if j < n and text[j] == ch:
                blank(i + 1, j)
                i = j + 1
            else:
                i += 1   # a lone quote, as in JSX text, opens nothing
            last = "a"
        elif ch == "`":
            i, last = template(i + 1), "a"
        elif ch == "}" and templates and templates[-1] == depth:
            templates.pop()
            i, last = template(i + 1), "a"
        else:
            depth += (ch == "{") - (ch == "}")
            if not ch.isspace():
                last = "a" if ch == "<" and text[i + 1:i + 2] == "/" else ch   # a closing tag, not a regex
            i += 1
        line += text.count("\n", start, i)
    return "".join(out), comments, "".join(kept)


def _code(lines):
    return _lex("\n".join(lines))[0].split("\n")


def strip_line(line):
    return _lex(line)[0]


# --- edges ---------------------------------------------------------------------
IMPORT = re.compile(r"""(?<![\w.$])(?:(?P<kw>import|export)\s+(?P<clause>(?:type\s+)?[\w$*{}\s,]*?)\s*from\s*|import\s*(?=["'])|(?:import|require)\s*\(\s*)(?P<q>["'])(?P<spec>[^"'\n]+)(?P=q)""")


def _imported_names(clause):
    clause = re.sub(r"^type\s+", "", (clause or "").strip())
    names = []
    braces = re.search(r"\{(.*)\}", clause, re.S)
    if braces:
        names = [re.split(r"\s+as\s+", re.sub(r"^type\s+", "", p.strip()))[0] for p in braces.group(1).split(",") if p.strip()]
        clause = clause[:braces.start()]
    return names + re.findall(r"(?:\*\s+as\s+)?([\w$]+)", clause)


def _candidates(stem):
    swapped = [re.sub(r"\.([cm]?)js(x?)$", rf".\g<1>ts\g<2>", stem)] if re.search(r"\.[cm]?jsx?$", stem) else []
    return ([stem] + swapped + [stem.removesuffix(".js") + ".tsx"] + [stem + e for e in EXTENSIONS + (".d.ts",)]
            + [f"{stem}/index{e}" for e in EXTENSIONS + (".d.ts",)])


def _json_with_comments(text):
    text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", text))


def _aliases(src):
    """[(directory, pattern prefix, target prefix)] from the `paths` of every tsconfig file."""
    out = []
    for f in src.all_files():
        if not re.search(r"(^|/)(tsconfig[^/]*|jsconfig)\.json$", f):
            continue
        try:
            options = _json_with_comments("\n".join(src.lines(f))).get("compilerOptions") or {}
        except (ValueError, AttributeError):
            continue
        here = os.path.dirname(f)
        base = os.path.normpath(os.path.join(here, options.get("baseUrl", ".")))
        paths = dict(options.get("paths") or {})
        if "baseUrl" in options:
            paths.setdefault("*", ["*"])   # a bare specifier is also read from the base directory
        for pattern, targets in paths.items():
            for target in targets:
                joined = os.path.normpath(os.path.join(base, target.rstrip("*")))
                out.append((here, pattern.rstrip("*"), "" if joined == "." else joined + ("/" if target == "*" or target.endswith("/*") else "")))
    return out


def _resolve(path, spec, known, aliases):
    """The repository file an import specifier names, or None."""
    spec = spec.split("?")[0]
    if spec.startswith("."):
        stems = [os.path.normpath(os.path.join(os.path.dirname(path), spec))]
    else:
        stems = [target + spec[len(prefix):] for here, prefix, target in aliases
                 if spec.startswith(prefix) and (not here or path.startswith(here + "/"))]
    return next((c for stem in stems for c in _candidates(stem) if c in known), None)


def _imports(text):
    """[(clause, specifier)] of the imports that are code and not text inside a comment or string."""
    code, _, uncommented = _lex(text)
    return [(m.group("clause"), m.group("spec")) for m in IMPORT.finditer(uncommented) if code[m.start()] == text[m.start()] != " "]


def edges(src, files):
    """Declarations and uses across the main files, in the shape the JVM adapter gives. TypeScript has no calls through
    ports. `unresolved` lists the files with a relative import that names no mapped file."""
    known, everything = set(files), set(src.all_files())
    aliases = _aliases(src) if files else []
    decl, uses, unresolved = {}, defaultdict(dict), []
    for a in files:
        lines = src.lines(a)
        decl[a] = {d["name"] for d in declarations(lines) if d["top"]}
        for clause, spec in _imports("\n".join(lines)):
            b = _resolve(a, spec, known, aliases)
            if b and b != a:
                names = uses[a].setdefault(b, [])
                names.extend(n for n in _imported_names(clause) or [os.path.basename(b)] if n not in names)
            elif spec.startswith(".") and not b and not _resolve(a, spec, everything, aliases) and a not in unresolved:
                if not re.search(r"\.(css|scss|svg|png|jpe?g|json|html|md|wasm)(\?.*)?$", spec):
                    unresolved.append(a)
    return dict(declares=decl, package={f: "" for f in files}, supertypes={f: {} for f in files},
                interfaces={f: set() for f in files}, uses=uses, injected=lambda x, y: False,
                unresolved=unresolved, unparsed=[])


# --- excerpts ------------------------------------------------------------------
TOP = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
                 r"(?P<kind>function\b\s*\*?|class\b|interface\b|type\b|enum\b|namespace\b|const\s+enum\b|const\b|let\b|var\b)\s*(?P<name>[\w$]+)")
MEMBER = re.compile(r"^\s*(?:(?:public|private|protected|static|readonly|async|override|abstract|get|set)\s+)*\*?"
                    r"(?P<name>#?[\w$]+)\s*(?:<[^>]*>)?\s*(?:\(|=\s*(?:async\s*)?(?:\(|[\w$]+\s*=>))")
KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "await", "new", "typeof", "function", "else", "do", "super", "constructor_"}
CONTINUES = (".", "?", ":", "&&", "||", "|", "&", "+", "=", ")", "]", "{")


def is_declaration(line):
    return bool(TOP.match(line))


def _first_line(lines, line):
    s = line
    while s > 1 and lines[s - 2].strip().startswith(("*", "/*", "//", "@")):
        s -= 1
    return s


def _end(code, start):
    """The last line of the statement that starts on a line: where its brackets are closed and the next line does not go on."""
    depth, base, last = 0, indent(code[start - 1]), start
    for i in range(start, len(code) + 1):
        t = code[i - 1]
        depth += sum(t.count(c) for c in "([{") - sum(t.count(c) for c in ")]}")
        if t.strip():
            last = i
        if depth > 0:
            continue
        if depth < 0:
            return max(start, i - 1)
        follows = next((x for x in code[i:] if x.strip()), "")
        if t.rstrip().endswith(";") or not follows or indent(follows) < base:
            return last
        if indent(follows) == base and not follows.strip().startswith(CONTINUES):
            return last
        if t.rstrip().endswith("}") and not follows.strip().startswith((".", "?", ":", "&&", "||", "|", "&", "+")):
            return last
    return last


def block(lines, start):
    return _first_line(lines, start), _end(_code(lines), start)


def body_end(lines, start):
    return _end(_code(lines), start)


def declarations_after_first(lines, s, e):
    code = _code(lines)
    first = next((i for i in range(s, e + 1) if code[i - 1].strip() and not code[i - 1].strip().startswith("@")), None)
    if first is None or not TOP.match(code[first - 1]):
        return []
    return [i for i in range(first + 1, e + 1) if TOP.match(code[i - 1]) and indent(code[i - 1]) == indent(code[first - 1])]


# --- doc comments ---------------------------------------------------------------
def declarations(lines):
    """[dict(name, line, start, end, type, top)] for the top-level declarations and the members of classes."""
    code, out, depth, classes = _code(lines), [], 0, []
    for i, t in enumerate(code, 1):
        classes = [d for d in classes if d[1] >= i]
        found = None
        if depth == 0 and (m := TOP.match(t)):
            found = (m.group("name"), m.group("kind") in ("class", "interface", "enum"), True)
            if m.group("kind") == "class":
                classes.append((depth + 1, _end(code, i)))
        elif classes and depth == classes[-1][0] and (m := MEMBER.match(t)) and m.group("name") not in KEYWORDS:
            found = (m.group("name"), False, False)
        if found:
            out.append(dict(name=found[0], line=i, start=_first_line(lines, i), end=_end(code, i), type=found[1], top=found[2]))
        depth += t.count("{") - t.count("}")
    return out


def doc_comment(lines, d):
    above = [i for i in range(d["start"], d["line"]) if lines[i - 1].strip().startswith(("/*", "*", "//"))]
    jsdoc = [i for i in above if not lines[i - 1].strip().startswith("//")]
    return jsdoc or above


def comment_at(lines, i):
    return _lex("\n".join(lines))[1].get(i)


def words(line):
    """A comment line without its comment marks."""
    return " ".join(re.sub(r"^(/\*\*?|\*/|\*|//+)|\*/$", "", line.strip()).split())


# --- callers -------------------------------------------------------------------
TYPE_LINE = re.compile(r"(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:class|interface)\s")
NOT_CODE = ("import ", "*", "/*", "//", "export * ", "export {")
NO_SYMBOL = ("/*", "*", "//", "@")
FUNCTIONS = (re.compile(r"^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?function\b\s*\*?\s*([\w$]+)"),
             re.compile(r"^(\s*)(?:export\s+)?(?:const|let|var)\s+([\w$]+)\s*(?::[^=]*)?=\s*(?:async\s*)?(?:function\b|(?:<[^>]*>)?\((?:[^()]|\([^()]*\))*\)?\s*(?::[^=]*)?(?:=>|$)|[\w$]+\s*=>)"),
             re.compile(r"^(\s+)(?:(?:public|private|protected|static|async|override|get|set)\s+)*(#?[\w$]+)\s*(?:<[^>]*>)?\([^;]*\)\s*(?::[^;={]+)?\{"))


def fun(path, text):
    for pattern in FUNCTIONS:
        m = pattern.match(text)
        if m and m.group(2) not in KEYWORDS:
            return len(m.group(1)), m.group(2)
    return None


def val(path, text):
    return None


def lam(path, text):
    return None


def supertypes(text, cls, language):
    return []


def is_private(line):
    return bool(re.match(r"\s*(private\s|#)", line))


def is_top_level(path, line):
    return indent(line) == 0


def imports_member(text, sym):
    return re.search(rf"import\s+(?:type\s+)?(?:[\w$]+\s*,\s*)?\{{[^}}]*(?<![\w$]){re.escape(sym)}(?![\w$])", text)


def declaration_of_symbol(sym):
    return re.compile(rf"\b(?:function|const|let|var|class)\s+{re.escape(sym)}\b")


def defines(path, line, sym):
    m = TOP.match(line) or MEMBER.match(line)
    return bool(m) and m.group("name") == sym


def code_lines(lines):
    """The lines with strings and comments blanked, so prose in a template literal is not read as a call."""
    return _code(lines)


def entry_of(lines, fun_line):
    return None


def opens_on_function(text):
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(NO_SYMBOL):
            continue
        return bool(fun("", line))
    return False
