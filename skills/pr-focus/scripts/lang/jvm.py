"""The JVM adapter, Kotlin and Java. Regex based, on purpose, because the map needs "A names something B declares",
not a compiler."""
import re
from collections import defaultdict
from functools import lru_cache

from content import COMMENT_MARK, squash

EXTENSIONS = (".kt", ".java")
LANGS = ("kotlin", "java")   # the highlight names of the excerpts this adapter reads, which covers .kts too
TEST_NAME = re.compile(r"(Test|Tests|IT|ITest|Spec|IntegrationTest)\.(kt|java)$")
PACKAGE_LAYERS = True
MAIN_ROOT = re.compile(r"(^|/)src/main/(kotlin|java)/")
MODIFIERS = r"(?:(?:public|internal|private|protected|data|sealed|enum|abstract|open|inline|value|annotation|final|static|fun|const|suspend|override|operator)\s+)*"
TOP_KT = re.compile(rf"^{MODIFIERS}(?:class|interface|object|typealias)\s+(\w+)"
                    r"|^(?:internal\s+|public\s+)?(?:suspend\s+)?fun\s+(?:<[^>]*>\s*)?(?:[\w.<>?, ]+\.)?(\w+)\s*\("
                    r"|^(?:internal\s+|public\s+)?(?:const\s+)?val\s+(?:[\w.<>?]+\.)?(\w+)")
TOP_JAVA = re.compile(r"^(?:(?:public|protected|private|abstract|final|static|sealed|non-sealed|strictfp)\s+)*(?:class|interface|enum|record|@interface)\s+(\w+)")



def is_test(path):
    return bool(TEST_NAME.search(path))


# --- layout ------------------------------------------------------------------
def split_module(path):
    """(module, path below the source root), or None for a file outside any module and source root."""
    m = MAIN_ROOT.search(path)
    if not m:
        return None
    return path[:m.start()].rstrip("/"), path[m.end():]


def rel_dir(directory):
    return re.sub(r"^.*?src/main/(?:kotlin|java)/", "", directory)


# --- parsing and edges ---------------------------------------------------------
def strip_code(lines):
    """Source lines without comments, imports, the package line and string contents."""
    out, in_block = [], False
    for t in lines:
        s = t.strip()
        if in_block:
            if "*/" in s:
                in_block = False
            continue
        if s.startswith("/*"):
            in_block = "*/" not in s
            continue
        if s.startswith(("*", "//", "import ", "package ")):
            continue
        t = re.sub(r'"(?:\\.|[^"\\])*"', '""', t)
        out.append(t.split("//", 1)[0])
    return "\n".join(out)


def package_of(lines):
    for t in lines:
        m = re.match(r"\s*package\s+([\w.`]+)", t)
        if m:
            return m.group(1).replace("`", "")
    return ""


def imports_of(lines):
    """Fully qualified imports. A static import of a member counts as an import of its class."""
    out = []
    for t in lines:
        m = re.match(r"\s*import\s+(static\s+)?([\w.`]+(?:\.\*)?)(?:\s+as\s+\w+)?\s*;?\s*$", t)
        if m:
            name = m.group(2).replace("`", "")
            if m.group(1):
                name = name.rsplit(".", 1)[0]
            out.append(name)
    return out


def declared_names(lines, language):
    names = set()
    for t in lines:
        if language == "kotlin":
            m = TOP_KT.match(t)
            if m:
                names.add(next(g for g in m.groups() if g))
        elif language == "java":
            m = TOP_JAVA.match(t)
            if m:
                names.add(m.group(1))
    return names


@lru_cache(maxsize=None)
def _declaration_of(name):
    """The patterns of a function and of any other declaration of a name, compiled once however many files ask."""
    return (re.compile(rf"\bfun\s+(?:<[^>]*>\s*)?(?:[\w.<>?]+\.)?{name}\s*\("),
            re.compile(rf"\b(?:class|interface|object|val|var|enum|record)\s+{name}\b"))


def declares_anywhere(body, name):
    return any(p.search(body) for p in _declaration_of(name))


def _split_top(s, sep=","):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "<(":
            depth += 1
        elif ch in ">)":
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def supertypes(text, cls, language):
    """The simple names of the types a class or interface extends or implements."""
    m = re.search(rf"\b(?:class|interface|object|enum|record)\s+{re.escape(cls)}\b", text)
    if not m:
        return []
    i, depth, head = m.end(), 0, ""
    while i < len(text):
        ch = text[i]
        if ch in "(<":
            depth += 1
        elif ch in ")>" and not (ch == ">" and text[i - 1] == "-"):
            depth -= 1
        elif ch == "{" and depth == 0:
            break
        head += ch
        i += 1
    head = re.sub(r"\([^()]*(?:\([^()]*\)[^()]*)*\)", "()", head) if language == "kotlin" else head
    names = []
    if language == "kotlin":
        after = head.split(":", 1)
        if len(after) == 2:
            for part in _split_top(re.sub(r"\bwhere\b.*", "", after[1])):
                part = re.sub(r"\s+by\s+.*", "", part).strip()
                mm = re.match(r"([\w.]+)", part)
                if mm:
                    names.append(mm.group(1).split(".")[-1])
    else:
        for kw in ("extends", "implements", "permits"):
            mm = re.search(rf"\b{kw}\s+(.+?)(?=\b(?:extends|implements|permits)\b|$)", head, re.S)
            if mm and kw != "permits":
                for part in _split_top(mm.group(1)):
                    n = re.match(r"\s*([\w.]+)", part)
                    if n:
                        names.append(n.group(1).split(".")[-1])
    return names


@lru_cache(maxsize=None)
def _held(name):
    """A property or constructor parameter of a type, compiled once per type name."""
    n = re.escape(name)
    return re.compile(rf"(?:val|var)\s+\w+\s*:\s*{n}\b|\b(?:private|protected)?\s*(?:final\s+)?{n}\s+\w+\s*[;,)=]")


def is_interface(text, name):
    return bool(re.search(rf"\binterface\s+{re.escape(name)}\b", text))


def edges(src, files):
    """Declarations, supertypes and uses across the main files. `uses[a][b]` is the names of b that a refers to, and
    `injected(x, y)` whether x holds a class declared in y as a property or constructor parameter, which is how a class
    delegates to another."""
    decl, pkg, supers, interfaces = {}, {}, {}, {}
    for f in files:
        L = src.lines(f)
        language = "kotlin" if f.endswith(".kt") else "java"
        decl[f] = declared_names(L, language)
        pkg[f] = package_of(L)
        text = "\n".join(L)
        supers[f] = {c: supertypes(text, c, language) for c in decl[f]}
        interfaces[f] = {c for c in decl[f] if is_interface(text, c)}
    imports = {f: imports_of(src.lines(f)) for f in files}
    body = {f: strip_code(src.lines(f)) for f in files}

    declared_by = defaultdict(list)
    for f in files:
        for n in decl[f]:
            declared_by[n].append(f)
    words = {f: set(re.findall(r"\w+", body[f])) for f in files}

    def visible(a, b, name):
        if pkg[a] == pkg[b]:
            return True
        full = f"{pkg[b]}.{name}"
        return any(i == full or i == f"{pkg[b]}.*" for i in imports[a])

    uses = defaultdict(dict)
    for a in files:
        for n in sorted(words[a]):   # sorted, so the same head always draws the same arrows
            for b in declared_by.get(n, ()):
                if b != a and not declares_anywhere(body[a], n) and visible(a, b, n):
                    uses[a].setdefault(b, []).append(n)

    def injected(x, y):
        return any(_held(n).search(body[x]) for n in decl[y])

    return dict(declares=decl, package=pkg, supertypes=supers, interfaces=interfaces, uses=uses, injected=injected,
                unresolved=[], unparsed=[])


# --- excerpts ------------------------------------------------------------------
MODIFIER = (r"(?:(?:public|private|protected|internal|abstract|final|open|override|static|data|sealed|enum|inline|value|annotation|"
            r"suspend|operator|infix|tailrec|const|lateinit|inner|companion|default|synchronized|native|external)\s+)")
KOTLIN_DECLARATION = re.compile(rf"^\s*{MODIFIER}*(?:fun|val|var|class|interface|object|typealias)\b")
JAVA_DECLARATION = re.compile(rf"^\s*{MODIFIER}+(?:class|interface|enum|record|@interface|[\w<>\[\],.? ]+\s+\w+\s*\()")
PROPERTY = re.compile(rf"^\s*{MODIFIER}*(?:val|var)\b")
CONTINUES = ("?.", ".", "?:", "&&", "||", "else", ":", "->")


def is_declaration(line):
    return bool(KOTLIN_DECLARATION.match(line) or JAVA_DECLARATION.match(line))


def code_of(line, in_string):
    """The line without string contents and a trailing line comment, and whether a triple-quoted string is still open after it."""
    out, i = [], 0
    while i < len(line):
        if in_string:
            end = line.find('"""', i)
            if end < 0:
                return "".join(out), True
            i, in_string = end + 3, False
            continue
        if line.startswith('"""', i):
            i, in_string = i + 3, True
            continue
        ch = line[i]
        if ch in "\"'":
            j = i + 1
            while j < len(line) and line[j] != ch:
                j += 2 if line[j] == "\\" else 1
            i = j + 1
            continue
        if line.startswith("//", i):
            break
        if line.startswith("/*", i):
            # A comment closed on its own line is skipped here, since a quote or // inside it would otherwise hide its end
            end = line.find("*/", i + 2)
            if end < 0:
                out.append("/*")
                break
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out), in_string


def indent(line):
    return len(line) - len(line.lstrip())


def block(lines, start):
    """From a declaration line up over its KDoc, comments and annotations, down to where it ends. A body in braces ends where its
    braces close, a Java field at its semicolon, and any other body on the last line before the next line no deeper than the declaration."""
    s = start
    while s > 1 and lines[s - 2].strip().startswith(("*", "/**", "//", "@")):
        s -= 1
    base = indent(lines[start - 1])
    parens = braces = 0
    mode, in_string, last = None, False, start
    for i in range(start, len(lines) + 1):
        raw = lines[i - 1]
        if (i > start and mode != "braces" and raw.strip() and not in_string and parens == 0 and braces == 0
                and (indent(raw) < base or indent(raw) == base and not raw.strip().startswith(CONTINUES))):
            break
        code, in_string = code_of(raw, in_string)
        for k, ch in enumerate(code):
            if ch in "([":
                parens += 1
            elif ch in ")]":
                parens -= 1
            elif ch == "{":
                braces += 1
                if mode is None and parens == 0:
                    mode = "braces"
            elif ch == "}":
                braces -= 1
            elif (ch == "=" and mode is None and parens == 0 and braces == 0
                  and code[k - 1:k] not in ("=", "!", "<", ">") and code[k + 1:k + 2] not in ("=", ">")):
                mode = "expression"
            elif ch == ";" and mode != "braces" and parens == 0 and braces == 0:
                return s, i
        if raw.strip():
            last = i
        if mode == "braces" and braces <= 0:
            return s, i
    return s, last


def declarations_after_first(lines, s, e):
    """Lines in s to e where a declaration starts at the indentation of the declaration the range opens with, after that one.
    A range that opens inside a body has no declaration to compare with and gives none, and one that opens on a property counts
    only the functions and types after it."""
    code = [i for i in range(s, e + 1) if lines[i - 1].strip() and not lines[i - 1].strip().startswith(("*", "/*", "//", "@"))]
    if not code or not is_declaration(lines[code[0] - 1]):
        return []
    found = [i for i in code if is_declaration(lines[i - 1])]
    base = indent(lines[found[0] - 1])
    later = [i for i in found[1:] if indent(lines[i - 1]) == base]
    # A range that opens on a val may be local statements in a body, where the next val is no new declaration
    if PROPERTY.match(lines[found[0] - 1]):
        later = [i for i in later if not PROPERTY.match(lines[i - 1])]
    return later


COMMENT_START = ("/**", "/*", "*", "//")
NAME = re.compile(r"\b(?:enum\s+class|annotation\s+class|fun|val|var|class|interface|object|typealias|enum|record|@interface)\s+(?:<[^>]*>\s*)?(?:[\w.<>?]+\.)?`?(\w+)"
                  r"|(\w+)\s*\(")
TYPE = re.compile(r"\b(?:class|interface|object|enum|record|@interface)\s")


# --- doc comments ---------------------------------------------------------------
def declarations(lines):
    """[dict(name, line, start, end, type)] for every declaration, start taken up over its KDoc and annotations."""
    out = []
    for i, t in enumerate(lines, 1):
        if not is_declaration(t) or t.strip().startswith(COMMENT_START):
            continue
        m = NAME.search(t)
        s, e = block(lines, i)
        name = "companion object" if re.search(r"\bcompanion\s+object\b(?!\s+\w)", t) else next((g for g in m.groups() if g), "?") if m else "?"
        out.append(dict(name=name, line=i, start=s, end=e, type=bool(TYPE.search(t))))
    # A val in a constructor is part of its type's header, and a val or a call inside a function body is a statement of that function
    headers = [(o["line"], header_end(lines, o["line"], o["end"])) for o in out if o["type"]]
    keep = []
    for d in out:
        if any(s < d["line"] <= e for s, e in headers):
            continue
        inner = [o for o in out if o is not d and o["line"] < d["line"] <= o["end"] and indent(lines[o["line"] - 1]) < indent(lines[d["line"] - 1])]
        if not inner or max(inner, key=lambda o: o["line"])["type"]:
            keep.append(d)
    return keep


BLOCK_COMMENT = re.compile(r"/\*.*?\*/")
ANNOTATION = re.compile(r"\s*@[\w.]+(?::[\w.]+)?(?:<[^>]*>)?\s*")


def only_annotations(code):
    """Whether the code, whose brackets balance, holds annotations with their arguments and nothing else."""
    i = 0
    while m := ANNOTATION.match(code, i):
        i, depth = m.end(), 0
        while i < len(code) and (depth or code[i] in "(["):
            depth += (code[i] in "([") - (code[i] in ")]")
            i += 1
    return not code[i:].strip()


def annotated_start(lines, fun_line):
    """The first line of the annotations above a function, however many lines their arguments take, or the function's own line."""
    start, pending, in_string, in_comment = None, "", False, False
    for i in range(1, fun_line):
        code, in_string = code_of(lines[i - 1], in_string)
        if in_comment:
            _, closed, code = code.partition("*/")
            in_comment = not closed
        code, opened, _ = BLOCK_COMMENT.sub("", code).partition("/*")
        in_comment = in_comment or bool(opened)
        if not pending:
            if not code.strip():
                continue
            if not code.lstrip().startswith("@"):
                start = None
                continue
            start = start or i
        pending += code + " "
        if sum(map(pending.count, "([")) <= sum(map(pending.count, ")]")):
            if not only_annotations(pending):
                start = None
            pending = ""
    return start or fun_line


def header_end(lines, start, end):
    """The line where a type's body opens, the first brace outside parentheses, or its last line when it has no body."""
    depth, in_string = 0, False
    for i in range(start, end + 1):
        code, in_string = code_of(lines[i - 1], in_string)
        for ch in code:
            depth += (ch in "([") - (ch in ")]")
            if ch == "{" and depth == 0:
                return i
    return end


def doc_comment(lines, d):
    """The line numbers of the KDoc, Javadoc or comment above a declaration."""
    return [i for i in range(d["start"], d["line"]) if lines[i - 1].strip().startswith(COMMENT_START + ("*/",))]


def words(line):
    """A comment line without its comment marks."""
    return squash(COMMENT_MARK.sub("", line.strip().removesuffix("*/")))


def comment_of(stripped):
    """The comment a line of code is or ends with, or None."""
    return stripped if stripped.startswith(COMMENT_START) else trailing_comment(stripped)


def trailing_comment(line):
    """The `//` comment at the end of a line of code, outside any string, or None."""
    i, quote = 0, None
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif line.startswith("//", i):
            return line[i:].strip()
        i += 1
    return None



# --- callers -------------------------------------------------------------------
ENTRY = {"PostMapping": "REST endpoint", "GetMapping": "REST endpoint", "PutMapping": "REST endpoint", "DeleteMapping": "REST endpoint",
         "PatchMapping": "REST endpoint", "RequestMapping": "REST endpoint", "GET": "REST endpoint", "POST": "REST endpoint",
         "PUT": "REST endpoint", "DELETE": "REST endpoint", "RabbitHandler": "RabbitMQ listener", "RabbitListener": "RabbitMQ listener",
         "KafkaListener": "Kafka listener", "JmsListener": "JMS listener", "SqsListener": "SQS listener", "Scheduled": "scheduled job",
         "EventListener": "Spring event", "TransactionalEventListener": "Spring event", "PostConstruct": "startup hook"}
MOD_KT = r"(?:(?:private|internal|protected|public|override|suspend|inline|operator|open|abstract)\s+)*"
FUN_KT = re.compile(rf"^(\s*)(?:@[\w.:]+(?:\([^)]*\))?\s+)*{MOD_KT}fun\s+(?:<[^>]*>\s*)?(?:[\w.<>?, ]+\.)?(\w+)\s*\(")
VAL_KT = re.compile(rf"^(\s*){MOD_KT}(?:val|var)\s+(\w+)")
LAMBDA_KT = re.compile(r"^(\s*)val\s+(\w+)\s*(?::[^=]*)?=\s*(?:\{|Mono\.defer\s*\{|\w+\s*\{)")
JAVA_MODS = {"public", "private", "protected", "static", "final", "abstract", "synchronized", "default", "native", "return", "new", "else", "throw", "if", "for", "while", "switch", "catch", "case", "assert", "try", "do"}
FUN_JAVA = re.compile(r"^(\s*)(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|private|protected|static|final|abstract|synchronized|default|native)\s+)*(?:<[^>]*>\s+)?([\w.\[\]?]+(?:<[^()]*?>)?(?:\[\])*)\s+(\w+)\s*\(")
TYPE_LINE = re.compile(r"(?:\w+ )*(?:class|object|interface|enum|record) ")
NOT_CODE = ("import ", "*", "/*", "//", "package ")   # lines that hold no call
NO_SYMBOL = ("/*", "*", "//", "@")                    # lines an excerpt may open with, before its declaration


def fun(path, text):
    """(indent, name) when the line declares a function or method."""
    if path.endswith(".kt"):
        m = FUN_KT.match(text)
        return (len(m.group(1)), m.group(2)) if m else None
    m = FUN_JAVA.match(text)
    if not m or m.group(2) in JAVA_MODS:
        return None
    return (len(m.group(1)), m.group(3))


def val(path, text):
    m = VAL_KT.match(text) if path.endswith(".kt") else None
    return (len(m.group(1)), m.group(2)) if m else None


def lam(path, text):
    m = LAMBDA_KT.match(text) if path.endswith(".kt") else None
    return (len(m.group(1)), m.group(2)) if m else None


def is_private(line):
    return bool(re.search(r"\bprivate\b", line))


def is_top_level(path, line):
    """Whether a function declared on this line is called by its bare name from other files."""
    return len(line) == len(line.lstrip()) and path.endswith(".kt")


def imports_member(text, sym):
    return re.search(rf"^import .*\.{re.escape(sym)}\s*;?$", text, re.M)


def declaration_of_symbol(sym):
    return re.compile(rf"\b(?:fun|val|var)\s+(?:<[^>]*>\s*)?(?:[\w.?<>, ]+\.)?{re.escape(sym)}\b")


def defines(path, line, sym):
    """Whether the line is the one that declares sym."""
    if re.search(rf"\b(fun|val|var|class|object|interface)\s+(<[^>]*>\s*)?([\w.?<>, ]+\.)?{re.escape(sym)}\b", line):
        return True
    f = fun(path, line) if path.endswith(".java") else None
    return bool(f) and f[1] == sym


def strip_line(line):
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', line).split("//", 1)[0]


def body_end(lines, start):
    """The last line of a declaration: past its parameter list, the first line back at its own indent, kept when it closes the body."""
    base = indent(lines[start - 1])
    depth, i = 0, start - 1
    while i < len(lines):
        depth += strip_line(lines[i]).count("(") - strip_line(lines[i]).count(")")
        if depth <= 0:
            break
        i += 1
    for j in range(i + 1, len(lines)):
        t = lines[j]
        if t.strip() and indent(t) <= base:
            return j + 1 if t.strip()[0] in "})" else j
    return len(lines)


def comment_at(lines, i):
    """The comment line i is or ends with, or None."""
    return comment_of(lines[i - 1].strip())


def entry_of(lines, fun_line):
    """What starts a function from outside the service, read from its annotations."""
    for i in range(fun_line - 2, max(-1, fun_line - 14), -1):
        t = lines[i].strip()
        if not t or t.endswith(("{", "}")) and not t.startswith("@"):
            break
        for a in re.findall(r"@(\w+)", t):
            if a in ENTRY:
                return ENTRY[a]
    return None


FUNCTION = re.compile(r"\bfun\s|^(?:(?:public|protected|private|static|final|abstract|synchronized)\s+)*[\w<>\[\],.? ]+\s+\w+\s*\(")


def opens_on_function(text):
    """Whether the first line of the excerpt that is no comment, KDoc or annotation declares a function or method."""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("/*", "*", "//", "@")):
            continue
        if re.search(r"\b(class|interface|object|enum|record)\s", s) and not re.search(r"\bfun\s", s):
            return False
        return bool(FUNCTION.search(s)) and not s.startswith(("return ", "if ", "if(", "val ", "var "))
    return False
