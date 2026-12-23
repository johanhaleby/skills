"""Where each name of a Kotlin or Java file is declared, for Cmd+click in the page's code boxes. Types, constructors and functions
only. A name gets a target only when exactly one declaration fits it, with the overloads of one type counted as one. A call on a
value gets one only when the file itself writes the value's type. A scan of the source like tested_by, not a compiler."""
import bisect
import re
from dataclasses import dataclass, field

EXTENSIONS = (".kt", ".java")
TOKEN = re.compile(r"`[^`\n]+`|[A-Za-z_]\w*|\d\w*|->|::|\?\.|\?:|!!|==|!=|\S")
NAME = re.compile(r"`|[A-Za-z_]")
# The words that are never a name. Kotlin's soft keywords such as get, open and data are names of functions too
KOTLIN_KEYWORDS = frozenset("""as break by catch class companion constructor continue do else false finally for fun if import in
init interface is null object out package reified return super suspend this throw true try typealias typeof val var when where
while""".split())
JAVA_KEYWORDS = frozenset("""abstract assert break case catch class const continue default do else enum extends false final
finally for goto if implements import instanceof interface native new null package private protected public return static
strictfp super switch synchronized this throw throws transient true try void volatile while""".split())     # primitives are types
# A lambda after one of these runs with its own `this`, so a bare name in it may be a member of that value
RECEIVER_LAMBDAS = {"apply", "run", "with"}
PAIRS = {")": "(", "]": "[", "}": "{"}


def blank(lines, java=False):
    """The lines with comments and string contents turned into spaces, each character keeping its place. Code inside a Kotlin
    string template stays."""
    out = []
    stack = []   # open contexts: "c" block comment, '"' string, '\"\"\"' raw string, or the brace depth of a ${ template
    for line in lines:
        res, i, n = list(line), 0, len(line)

        def wipe(a, b):
            res[a:b] = " " * (b - a)

        while i < n:
            top = stack[-1] if stack else None
            two, three = line[i:i + 2], line[i:i + 3]
            if top == "c":
                if two == "*/":
                    stack.pop()
                    wipe(i, i + 2)
                    i += 2
                elif two == "/*" and not java:
                    stack.append("c")
                    wipe(i, i + 2)
                    i += 2
                else:
                    wipe(i, i + 1)
                    i += 1
            elif top in ('"', '"""'):
                if top == '"' and line[i] == "\\":
                    wipe(i, i + 2)
                    i += 2
                elif line.startswith(top, i) and not (top == '"""' and line[i + 3:i + 4] == '"'):
                    stack.pop()
                    i += len(top)
                elif not java and two == "${":
                    stack.append(0)
                    i += 2
                elif not java and line[i] == "$" and (m := re.match(r"[A-Za-z_]\w*", line[i + 1:])):
                    i += 1 + m.end()
                else:
                    wipe(i, i + 1)
                    i += 1
            else:
                if two == "//":
                    wipe(i, n)
                    break
                if two == "/*":
                    stack.append("c")
                    wipe(i, i + 2)
                    i += 2
                elif three == '"""':
                    stack.append('"""')
                    i += 3
                elif line[i] == '"':
                    stack.append('"')
                    i += 1
                elif line[i] == "'" and (m := re.match(r"'(\\u[0-9a-fA-F]{4}|\\.|[^\\'])'", line[i:])):
                    wipe(i + 1, i + m.end() - 1)
                    i += m.end()
                elif isinstance(top, int) and line[i] == "{":
                    stack[-1] += 1
                    i += 1
                elif isinstance(top, int) and line[i] == "}":
                    if top:
                        stack[-1] -= 1
                    else:
                        stack.pop()
                    i += 1
                else:
                    i += 1
        # A plain string never runs past its line
        while stack and stack[-1] == '"':
            stack.pop()
        out.append("".join(res))
    return out


@dataclass(eq=False)
class Type:
    name: str
    fqn: str
    file: "File"
    line: int
    outer: "Type" = None
    kind: str = "class"
    body: tuple = (-1, -1)     # token range of its braces
    end: int = 0
    supers: list = field(default_factory=list)
    members: dict = field(default_factory=dict)   # name -> [Fun]
    statics: dict = field(default_factory=dict)   # those of the companion
    types: dict = field(default_factory=dict)
    props: dict = field(default_factory=dict)     # name -> written type or None
    values: set = field(default_factory=set)      # enum entries


@dataclass(eq=False)
class Fun:
    name: str
    file: "File"
    line: int
    end: int
    owner: Type = None
    receiver: str = None
    private: bool = False
    scope: tuple = None        # token range a local function is visible in
    params: tuple = ()         # written parameter types, None for one that can't be compared
    override: bool = False

    def redeclares(self, above, siblings):
        """Whether this function overrides `above`, one of the `siblings` a supertype declares under the name."""
        if len(self.params) != len(above.params):
            return False
        if self.params == above.params and None not in self.params:
            return True
        return self.override and sum(len(s.params) == len(above.params) for s in siblings) == 1


@dataclass(frozen=True)
class External:
    """A type that no file of the project declares, such as String."""
    name: str


class File:
    def __init__(self, path, lines):
        self.path, self.lines = path, lines
        self.java = path.endswith(".java")
        self.code = blank(lines, self.java)
        self.tok, self.line, self.col = [], [], []
        for i, text in enumerate(self.code, 1):
            for m in TOKEN.finditer(text):
                self.tok.append(m[0])
                self.line.append(i)
                self.col.append(m.start())
        self.match = {}
        open_at = []
        for i, t in enumerate(self.tok):
            if t in ("(", "[", "{"):
                open_at.append(i)
            elif t in PAIRS:
                while open_at and self.tok[open_at[-1]] != PAIRS[t]:
                    open_at.pop()
                if open_at:
                    o = open_at.pop()
                    self.match[o], self.match[i] = i, o
        self.package, self.imports, self.wild = "", {}, []
        for text in self.code:
            if m := re.match(r"\s*package\s+([\w.]+)", text):
                self.package = m[1]
            elif m := re.match(r"\s*import\s+(?:static\s+)?([\w.]*\w)(\.\*)?(?:\s+as\s+(\w+))?", text):
                if m[2]:
                    self.wild.append(m[1])
                else:
                    self.imports[m[3] or m[1].rsplit(".", 1)[-1]] = m[1]
        self.types, self.funs, self.binds = [], [], {}
        self.declared = set()     # tokens that name a declaration, which are no use
        self.type_params = set()
        self.bodies = []          # token ranges from a function's parameter list to its end

    def at(self, i):
        return self.tok[i] if 0 <= i < len(self.tok) else ""

    def name(self, i):
        return self.at(i).strip("`")

    def is_name(self, i):
        t = self.at(i)
        return bool(NAME.match(t)) and t not in (JAVA_KEYWORDS if self.java else KOTLIN_KEYWORDS)

    def block_end(self, i):
        """The token that closes the innermost braces around a token."""
        j = i - 1
        while j >= 0:
            if self.tok[j] == "{" and self.match.get(j, -1) > i:
                return self.match[j]
            j -= 1
        return len(self.tok)

    def bind(self, name, type_ref, start, end):
        self.binds.setdefault(name, []).append((start, end, type_ref))

    # --- reading types -----------------------------------------------------------
    def skip_angles(self, i):
        """The token after the <...> that starts at i, or i."""
        if self.at(i) != "<":
            return i
        depth, j = 0, i
        while j < len(self.tok):
            t = self.tok[j]
            if t == "<":
                depth += 1
            elif t == ">":
                depth -= 1
                if not depth:
                    return j + 1
            elif t in ("{", "}", ";"):
                return i
            j += 1
        return i

    def type_ref(self, i):
        """(dotted name or None, the token after) of the type written at i."""
        while self.at(i) == "@":
            i = self.skip_annotation(i)
        if self.at(i) == "(":   # a function type, or one in parentheses
            j = self.match.get(i, i) + 1
            if self.at(j) == "->":
                return None, self.type_ref(j + 1)[1]
            return None, j
        if self.at(i) == "suspend":
            return None, self.type_ref(i + 1)[1]
        parts = []
        while self.is_name(i):
            parts.append(self.name(i))
            i = self.skip_angles(i + 1)
            if self.at(i) == "." and self.at(i + 1) != "(":
                i += 1
            else:
                break
        while self.at(i) in ("?", "[", "]"):
            if self.at(i) == "[":   # an array is not its element
                parts = []
            i += 1
        if self.at(i) == "." and self.at(i + 1) == "(":   # a function type with a receiver
            j = self.match.get(i + 1, i + 1) + 1
            return None, self.type_ref(j + 1)[1] if self.at(j) == "->" else j
        return ".".join(parts) or None, i

    def skip_annotation(self, i):
        i += 1
        if self.at(i + 1) == ":":   # @field:Autowired
            i += 2
        while self.is_name(i) and self.at(i + 1) == ".":
            i += 2
        i += 1
        if self.at(i) == "(" and self.col[i] == self.col[i - 1] + len(self.tok[i - 1]):
            i = self.match.get(i, i) + 1
        return i

    def modifiers(self, i):
        """The words before a declaration's keyword, on any line."""
        out, j = set(), i - 1
        while j >= 0:
            t = self.tok[j]
            if t == ")" and j in self.match:
                j = self.match[j] - 1
            elif NAME.match(t) or t in ("@", ":", "."):
                out.add(t)
                if t in ("{", "}", ";", "val", "var"):
                    break
                j -= 1
            else:
                break
        return out


class Index:
    def __init__(self, src, paths=None):
        paths = [p for p in (paths if paths is not None else src.all_files()) if p.endswith(EXTENSIONS)]
        if hasattr(src, "preload"):
            src.preload(paths)
        self.files = {p: File(p, src.lines(p)) for p in paths}
        self.by_fqn, self.top_funs, self.extensions = {}, {}, {}
        for f in self.files.values():
            (self.parse_java if f.java else self.parse_kotlin)(f)
        self.type_names = {t.name for f in self.files.values() for t in f.types}
        self.fun_names = {d.name for f in self.files.values() for d in f.funs}

    # --- declarations ------------------------------------------------------------
    def owner_at(self, f, i):
        """The innermost type whose braces hold a token, a companion counting as its class."""
        best = None
        for t in f.types:
            if t.body[0] < i < t.body[1] and (best is None or t.body[0] > best.body[0]):
                best = t
        return best

    def add_type(self, f, name_at, kind, outer):
        name = f.name(name_at)
        prefix = outer.fqn if outer else f.package
        t = Type(name, f"{prefix}.{name}" if prefix else name, f, f.line[name_at], outer, kind, end=f.line[name_at])
        f.types.append(t)
        f.declared.add(name_at)
        if outer:
            outer.types.setdefault(name, t)
        self.by_fqn.setdefault(t.fqn, []).append(t)
        return t

    def add_fun(self, f, d):
        f.funs.append(d)
        if d.receiver:
            self.extensions.setdefault(d.name, []).append(d)
        elif d.scope:
            return
        elif d.owner:
            d.owner.members.setdefault(d.name, []).append(d)
        else:
            self.top_funs.setdefault((f.package, d.name), []).append(d)

    def parse_kotlin(self, f):
        companions = []   # (body, class)
        bodies = set()    # the braces that open a type or a function
        for i, word in enumerate(f.tok):
            prev = f.at(i - 1)
            if word in ("class", "interface", "object") and prev not in (".", "::"):
                self.kotlin_type(f, i, word, companions, bodies)
            elif word == "typealias" and f.is_name(i + 1):
                self.add_type(f, i + 1, "alias", None)
            elif word == "fun" and prev != "." and f.at(i + 1) != "interface":
                self.kotlin_fun(f, i, companions, bodies)
            elif word in ("val", "var"):
                self.kotlin_value(f, i, companions)
            elif word == "{" and i not in bodies:
                self.kotlin_lambda(f, i)
            elif word == "for" and f.at(i + 1) == "(":
                end = f.match.get(i + 1, i + 1)
                for j in range(i + 2, end):
                    if f.at(j) == "in":
                        break
                    if f.is_name(j):
                        f.bind(f.name(j), None, j, f.block_end(i))
            elif word == "catch" and f.at(i + 1) == "(" and f.is_name(i + 2):
                ref = f.type_ref(i + 4)[0] if f.at(i + 3) == ":" else None
                body = f.match.get(i + 1, i + 1) + 1
                f.bind(f.name(i + 2), ref, i + 2, f.match.get(body, body))

    def kotlin_type(self, f, i, word, companions, bodies):
        companion = word == "object" and f.at(i - 1) == "companion"
        outer = self.owner_at(f, i)
        named = f.is_name(i + 1) and f.line[i + 1] == f.line[i]
        j = i + 2 if named else i + 1
        if companion:
            t = outer
            if named:
                f.declared.add(i + 1)
        elif named:
            t = self.add_type(f, i + 1, "object" if word == "object" else word, outer)
        else:   # an anonymous object
            t = Type("", f"{f.path}:{i}", f, f.line[i], outer, "object", end=f.line[i])
            f.types.append(t)
        after = f.skip_angles(j)
        self.note_type_params(f, j, after)
        j = after
        while f.at(j) in ("private", "internal", "public", "protected", "constructor", "@"):
            j = f.skip_annotation(j) if f.at(j) == "@" else j + 1
        ctor = None
        if f.at(j) == "(" and j in f.match:
            ctor, j = (j, f.match[j]), f.match[j] + 1
        supers = []
        if f.at(j) == ":":
            j += 1
            while True:
                ref, k = f.type_ref(j)
                if ref:
                    supers.append(ref)
                j = k
                if f.at(j) == "(" and j in f.match:
                    j = f.match[j] + 1
                if f.at(j) == "by":
                    while j < len(f.tok) and f.at(j) not in (",", "{") and f.line[j] == f.line[k - 1]:
                        j = f.match[j] + 1 if f.at(j) in ("(", "[") and j in f.match else j + 1
                if f.at(j) != ",":
                    break
                j += 1
        body = (j, f.match[j]) if f.at(j) == "{" and j in f.match else None
        if body:
            bodies.add(j)
        if t is None:
            return
        if companion:
            if body:
                companions.append((body, t))
            return
        t.supers = supers
        t.body = body or (-1, -1)
        t.end = f.line[body[1]] if body else f.line[min(j, len(f.tok)) - 1]
        if ctor:
            for name_at, ref, is_prop in self.params(f, *ctor):
                if is_prop:
                    t.props[f.name(name_at)] = ref
                f.bind(f.name(name_at), ref, name_at, body[1] if body else ctor[1])
        if body and "enum" in f.modifiers(i):
            k = body[0] + 1
            while k < body[1] and f.at(k) not in (";", "}"):
                while f.at(k) == "@":
                    k = f.skip_annotation(k)
                if f.is_name(k):
                    t.values.add(f.name(k))
                    f.declared.add(k)
                    k += 1
                while k < body[1] and f.at(k) not in (",", ";"):
                    k = f.match[k] + 1 if f.at(k) in ("(", "{") and k in f.match else k + 1
                if f.at(k) == ",":
                    k += 1

    def note_type_params(self, f, a, b):
        for k in range(a, b):
            if f.at(k - 1) in ("<", ",", "reified") and f.is_name(k):
                f.type_params.add(f.name(k))

    def params(self, f, a, b):
        """(name token, written type, is a property) of each `name: Type` between two parentheses."""
        out, j = [], a + 1
        while j < b:
            prop = False
            while f.at(j) == "@" or (f.at(j) in ("private", "public", "protected", "internal", "override", "vararg", "noinline",
                                                  "crossinline", "open", "final", "val", "var") and f.at(j + 1) != ":"):
                prop = prop or f.at(j) in ("val", "var")
                j = f.skip_annotation(j) if f.at(j) == "@" else j + 1
            if f.is_name(j) and f.at(j + 1) == ":":
                ref, k = f.type_ref(j + 2)
                if "vararg" in (f.at(j - 1), f.at(j - 2)):
                    ref = None
                out.append((j, ref, prop))
                f.declared.add(j)
                j = k
            while j < b and f.at(j) != ",":
                j = f.match[j] + 1 if f.at(j) in ("(", "{", "[") and j in f.match else f.skip_angles(j) if f.at(j) == "<" and f.skip_angles(j) != j else j + 1
            j += 1
        return out

    def expression_end(self, f, start):
        """The last line of the expression body of a declaration that starts on line `start`."""
        indent = len(f.code[start - 1]) - len(f.code[start - 1].lstrip())
        end, depth = start, 0
        for n in range(start, len(f.code) + 1):
            text = f.code[n - 1]
            s = text.strip()
            if n > start and depth <= 0 and s and len(text) - len(text.lstrip()) <= indent and not re.match(r"[.?)\]}]|&&|\|\|", s):
                break
            depth += sum(s.count(c) for c in "([{") - sum(s.count(c) for c in ")]}")
            if depth < 0:
                break
            if s:
                end = n
        return end

    def kotlin_fun(self, f, i, companions, bodies):
        j = f.skip_angles(i + 1)
        self.note_type_params(f, i + 1, j)
        # The last name before the parameters is the function, what is in front of it the type it extends
        parts, k = [], j
        while f.is_name(k) or f.at(k) in (".", "?", "?."):
            if f.is_name(k):
                parts.append(k)
                k = f.skip_angles(k + 1)
            else:
                k += 1
        if not parts or f.at(k) != "(" or k not in f.match:
            return
        name_at, close = parts[-1], f.match[k]
        f.declared.add(name_at)
        receiver = ".".join(f.name(p) for p in parts[:-1]) or None
        after = close + 1
        if f.at(after) == ":":
            after = f.type_ref(after + 1)[1]
        line = f.line[name_at]
        if f.at(after) == "{" and after in f.match:
            bodies.add(after)
            last, end = f.match[after], f.line[f.match[after]]
        elif f.at(after) == "=":
            end = self.expression_end(f, f.line[i])
            last = bisect.bisect_right(f.line, end) - 1
        else:
            last, end = after - 1, f.line[min(after, len(f.tok)) - 1]
        owner = next((t for body, t in companions if body[0] < i < body[1]), None)
        static = owner is not None
        owner = owner or self.owner_at(f, i)
        params, words = self.params(f, k, close), f.modifiers(i)
        # A function inside a function is visible only there
        local = any(d_start < i < d_end and (not owner or owner.body[0] < d_start) for d_start, d_end in f.bodies)
        d = Fun(f.name(name_at), f, line, end, None if local else owner, receiver, "private" in words,
                (i, f.block_end(i)) if local else None, tuple(ref for _, ref, _ in params), "override" in words)
        if static and not receiver and not local:
            f.funs.append(d)
            owner.statics.setdefault(d.name, []).append(d)
        else:
            self.add_fun(f, d)
        f.bodies.append((close, last + 1))
        for name_tok, ref, _ in params:
            f.bind(f.name(name_tok), ref, name_tok, last + 1)

    def kotlin_value(self, f, i, companions):
        j = f.skip_angles(i + 1)
        if f.at(j) == "(":   # a destructuring declaration
            for k in range(j + 1, f.match.get(j, j)):
                if f.is_name(k):
                    f.declared.add(k)
                    f.bind(f.name(k), None, k, f.block_end(i))
            return
        parts = []
        while f.is_name(j):
            parts.append(j)
            j = f.skip_angles(j + 1)
            if f.at(j) != ".":
                break
            j += 1
        if not parts:
            return
        name_at = parts[-1]
        name = f.name(name_at)
        f.declared.add(name_at)
        if f.at(i - 1) == "(" or f.at(i - 1) == ",":   # a constructor property, which the parameter list reads
            return
        ref = None
        if f.at(j) == ":":
            ref = f.type_ref(j + 1)[0]
        elif f.at(j) == "=":
            ref = self.constructed(f, j + 1)
        owner = next((t for body, t in companions if body[0] < i < body[1]), None) or self.owner_at(f, i)
        local = any(a < i < b for a, b in f.bodies if not owner or owner.body[0] < a)
        if len(parts) > 1:
            return   # an extension property is no value on its own
        if local:
            f.bind(name, ref, name_at, f.block_end(i))
        elif owner and (block := f.block_end(i)) != owner.body[1] and not any(body[1] == block for body, t in companions if t is owner):
            f.bind(name, ref, name_at, block)   # inside init or a lambda of the class body
        elif owner:
            owner.props[name] = ref
        else:
            f.bind(name, ref, 0, len(f.tok))

    def constructed(self, f, i):
        """The type of an initializer that is one constructor call and nothing more, else None."""
        parts = []
        while f.is_name(i):
            parts.append(f.name(i))
            i = f.skip_angles(i + 1)
            if f.at(i) != ".":
                break
            i += 1
        if not parts or not parts[-1][:1].isupper() or parts[-1].isupper() or f.at(i) != "(" or i not in f.match:
            return None
        end = f.match[i]
        if f.at(end + 1) in (".", "?.") or f.at(end + 1) in ("!!", "{", "[") and f.line[end + 1] == f.line[end]:
            return None
        return ".".join(parts)

    def kotlin_lambda(self, f, i):
        """Binds the parameters of the lambda that opens at i, whose types the file seldom writes."""
        end = f.match.get(i)
        if end is None:
            return
        j, found = i + 1, []
        while j < end:
            if f.is_name(j):
                name_at, ref = j, None
                j += 1
                if f.at(j) == ":":
                    ref, j = f.type_ref(j + 1)
                found.append((name_at, ref))
            elif f.at(j) == "(" and j in f.match:
                found += [(k, None) for k in range(j + 1, f.match[j]) if f.is_name(k)]
                j = f.match[j] + 1
            else:
                break
            if f.at(j) != ",":
                break
            j += 1
        if f.at(j) != "->":
            found = []
        f.bind("it", None, i, end)
        for name_at, ref in found:
            if f.name(name_at)[:1].islower() or f.name(name_at) == "_":
                f.declared.add(name_at)
                f.bind(f.name(name_at), ref, name_at, end)

    def parse_java(self, f):
        for i, word in enumerate(f.tok):
            if word in ("class", "interface", "enum", "record") and f.at(i - 1) != "." and f.is_name(i + 1):
                outer = self.owner_at(f, i)
                t = self.add_type(f, i + 1, word, outer)
                j = f.skip_angles(i + 2)
                self.note_type_params(f, i + 2, j)
                if f.at(j) == "(" and j in f.match:   # a record's components
                    for name_at, ref in self.java_params(f, j, f.match[j]):
                        t.props[f.name(name_at)] = ref
                        f.bind(f.name(name_at), ref, name_at, len(f.tok))
                    j = f.match[j] + 1
                while j < len(f.tok) and f.at(j) not in ("{", ";"):
                    if f.at(j) in ("extends", "implements", ","):
                        ref, j = f.type_ref(j + 1)
                        if ref:
                            t.supers.append(ref)
                    else:
                        j += 1
                if f.at(j) == "{" and j in f.match:
                    t.body = j, f.match[j]
                    t.end = f.line[f.match[j]]
                    if word == "enum":
                        k = j + 1
                        while f.is_name(k):
                            t.values.add(f.name(k))
                            f.declared.add(k)
                            k += 1
                            while k < f.match[j] and f.at(k) not in (",", ";"):
                                k = f.match[k] + 1 if f.at(k) in ("(", "{") and k in f.match else k + 1
                            if f.at(k) != ",":
                                break
                            k += 1
        for i, word in enumerate(f.tok):
            if word == "(" and i in f.match and f.is_name(i - 1):
                self.java_method(f, i)
            elif f.is_name(i) and f.at(i + 1) in ("=", ";", ":") and (f.is_name(i - 1) and f.at(i - 1) != "return" or f.at(i - 1) in (">", "]")):
                self.java_value(f, i)
            elif word == "->":
                first = f.match.get(i - 1, i - 1) if f.at(i - 1) == ")" else i - 1
                body = i + 1
                end = f.match.get(body, f.block_end(i))
                for k in range(first, i):
                    if f.is_name(k) and f.at(k + 1) in ("->", ",", ")"):
                        f.declared.add(k)
                        f.bind(f.name(k), None, k, end)

    def java_params(self, f, a, b):
        out, j = [], a + 1
        while j < b:
            while f.at(j) in ("final", "@"):
                j = f.skip_annotation(j) if f.at(j) == "@" else j + 1
            ref, k = f.type_ref(j)
            while f.at(k) == ".":
                k += 1
            if f.is_name(k):
                f.declared.add(k)
                out.append((k, ref))
                k += 1
            while k < b and f.at(k) != ",":
                k += 1
            j = k + 1
        return out

    def java_method(self, f, i):
        name_at, close = i - 1, f.match[i]
        owner = self.owner_at(f, i)
        if not owner or f.block_end(name_at) != owner.body[1]:
            return
        before = f.at(name_at - 1)
        if not (f.is_name(name_at - 1) or before in (">", "]", "void") or before in ("public", "private", "protected")) or before == "new":
            return
        after = close + 1
        while after < len(f.tok) and f.at(after) not in ("{", ";", "=") and (f.at(after) == "throws" or f.at(after) in (",", ".") or f.is_name(after)):
            after += 1
        if f.at(after) not in ("{", ";"):
            return
        f.declared.add(name_at)
        last = f.match.get(after, after) if f.at(after) == "{" else after
        params, words = self.java_params(f, i, close), f.modifiers(name_at)
        if f.name(name_at) != owner.name:
            self.add_fun(f, Fun(f.name(name_at), f, f.line[name_at], f.line[last], owner, private="private" in words,
                                params=tuple(ref for _, ref in params), override="Override" in words))
        for k, ref in params:
            f.bind(f.name(k), ref, k, last)

    def java_value(self, f, i):
        start = i - 1
        while start > 0 and f.at(start - 1) not in (";", "{", "}", "(", ")"):
            start -= 1
        ref = None
        k = start
        while f.at(k) in ("private", "public", "protected", "static", "final", "transient", "volatile", "@"):
            k = f.skip_annotation(k) if f.at(k) == "@" else k + 1
        if k < i:
            ref = f.type_ref(k)[0]
        if ref == "var":
            ref = self.constructed(f, i + 3) if f.at(i + 2) == "new" else None
        f.declared.add(i)
        owner = self.owner_at(f, i)
        block = f.block_end(i)
        if owner and block == owner.body[1]:
            owner.props[f.name(i)] = ref
        else:
            f.bind(f.name(i), ref, i, block if f.at(start - 1) != "(" else f.block_end(f.match.get(start - 1, i) + 2))

    # --- resolving a type --------------------------------------------------------
    def enclosing(self, f, i):
        t = self.owner_at(f, i)
        while t:
            yield t
            t = t.outer

    def one(self, fqn):
        found = self.by_fqn.get(fqn, [])
        return found[0] if len(found) == 1 else None

    def head_type(self, f, name, i):
        """The type a simple name means at a token. Returns a Type, an External, or None when two fit."""
        for t in self.enclosing(f, i):
            if name in t.types:
                return t.types[name]
            if t.name == name:
                return t
        top = [t for t in f.types if t.name == name and not t.outer]
        if top:
            return top[0] if len(top) == 1 else None
        if name in f.imports:
            fqn = f.imports[name]
            if fqn in self.by_fqn:
                return self.one(fqn)
            return External(name)
        here = f"{f.package}.{name}" if f.package else name
        if here in self.by_fqn:
            return self.one(here)
        found = [t for w in f.wild for t in self.by_fqn.get(f"{w}.{name}", [])]
        if found:
            return found[0] if len(found) == 1 else None
        return External(name)

    def resolve_type(self, f, ref, i):
        if not ref:
            return None
        if ref in self.by_fqn:
            return self.one(ref)
        first, *rest = ref.split(".")
        t = self.head_type(f, first, i)
        for part in rest:
            if part == "Companion" and isinstance(t, Type):
                continue
            t = t.types.get(part) if isinstance(t, Type) else None
        return t

    def super_levels(self, t):
        """The type itself, then what it extends and implements, one level at a time."""
        seen, level = set(), [t]
        while level:
            yield level
            seen.update(level)
            above = []
            for x in level:
                if isinstance(x, Type):
                    for ref in x.supers:
                        s = self.resolve_type(x.file, ref, x.body[0] if x.body[0] >= 0 else 0) if ref != x.name else External(ref)
                        if s is not None and s not in seen and s not in above:
                            above.append(s)
            level = above

    # --- resolving a function ----------------------------------------------------
    def member(self, f, t, name, instance=True, static=True):
        """The declaration of a type or of its nearest supertype. Returns a Fun, None when there is none, and False when
        two types declare the name and neither overrides the other."""
        nearest, lower = [], []
        for level in self.super_levels(t):
            here = []
            for x in level:
                if not isinstance(x, Type):
                    continue
                ds = (x.members.get(name, []) if instance else []) + (x.statics.get(name, []) if static else [])
                ds = [d for d in ds if not d.private or d.file is f]
                if ds:
                    here.append(ds)
            if not nearest and len(here) > 1:
                return False
            if nearest and not all(any(d.redeclares(above, ds) for d in lower) for ds in here for above in ds):
                return False
            lower += [d for ds in here for d in ds]
            nearest = nearest or [d for ds in here for d in ds]
        return min(nearest, key=lambda d: d.line) if nearest else None

    @staticmethod
    def only(found):
        """The first of the declarations when one scope holds them all, else None."""
        scopes = {(d.file.path, id(d.owner), d.scope, d.receiver) for d in found}
        return min(found, key=lambda d: d.line) if len(scopes) == 1 else None

    def visible_extensions(self, f, t, name, i):
        """The visible extension functions of this name on a type or a supertype of it."""
        kinds = [x for level in self.super_levels(t) for x in level]
        names = {x.name for x in kinds if x.name}
        fqn = f.imports.get(name)
        found = []
        for d in self.extensions.get(name, []):
            g = d.file
            on = self.resolve_type(g, d.receiver, 0)
            if not (on in kinds if isinstance(on, Type) else on is not None and on.name in names):
                continue
            if d.scope:
                visible = g is f and d.scope[0] < i < d.scope[1]
            elif d.owner:
                visible = d.owner in self.enclosing(f, i)
            elif d.private:
                visible = g is f
            else:
                visible = (g is f or fqn == f"{g.package}.{name}".lstrip(".")
                           or fqn is None and (g.package == f.package or g.package in f.wild))
            if visible:
                found.append(d)
        return found

    def binding(self, f, name, i):
        """(found, written type) of the local, parameter or property a name means at a token."""
        hits = [b for b in f.binds.get(name, []) if b[0] <= i <= b[1]]
        owner_start = -1
        for t in self.enclosing(f, i):
            if name in t.props:
                inner = [b for b in hits if b[0] > t.body[0] >= 0]
                if not inner:
                    return True, t.props[name]
                hits = inner
                break
        if hits:
            return True, max(hits, key=lambda b: b[0])[2]
        return False, None

    def lambda_receiver(self, f, i):
        """Whether an `apply`, `run` or `with` lambda surrounds a token, and the type of its value when the file writes it."""
        j = i - 1
        while j >= 0:
            if f.tok[j] == "{" and f.match.get(j, -1) > i:
                before = f.at(j - 1)
                if before in ("apply", "run") and f.at(j - 2) in (".", "?."):
                    got = self.value_type(f, j - 3)
                    return True, got and got[0]
                if before == ")" and f.at(f.match.get(j - 1, 0) - 1) == "with":
                    o = f.match[j - 1]
                    got = self.value_type(f, o + 1) if o + 2 == j - 1 else None
                    return True, got and got[0]
            j -= 1
        return False, None

    def extended_here(self, f, i):
        """The receiver type of the extension function around a token, or None."""
        line = f.line[i]
        around = [d for d in f.funs if d.line <= line <= d.end]
        if not around:
            return None
        d = max(around, key=lambda d: d.line)
        return self.resolve_type(f, d.receiver, i) if d.receiver else None

    def value_type(self, f, p):
        """(type, whether it is named by its own name) of the value that ends at token p, or None when the file doesn't say."""
        word = f.name(p)
        if word == "this":
            if self.lambda_receiver(f, p)[0]:
                return None
            t = self.extended_here(f, p) or self.owner_at(f, p)
            return (t, False) if t else None
        if word == "super":
            t = self.owner_at(f, p)
            above = list(self.super_levels(t))[1:2] if t else []
            return (above[0][0], False) if above and len(above[0]) == 1 else None
        if f.at(p) == ")":
            o = f.match.get(p)
            if o is None:
                return None
            c = o - 1
            while f.at(c) == ">":
                while c > 0 and f.at(c) != "<":
                    c -= 1
                c -= 1
            if not f.is_name(c) or not f.name(c)[:1].isupper() or f.at(c - 1) in (".", "?."):
                return None
            t = self.resolve_type(f, f.name(c), c)
            return (t, False) if t else None
        if not f.is_name(p):
            return None
        if f.at(p - 1) in (".", "?."):
            if f.at(p - 2) == "this":
                t = self.owner_at(f, p)
                if not t or word not in t.props:
                    return None
                got = self.resolve_type(f, t.props[word], p)
                return (got, False) if got else None
            start = p
            while f.at(start - 1) == "." and f.is_name(start - 2):
                start -= 2
            if not f.name(start)[:1].isupper() and "." not in f.imports.get(f.name(start), ""):
                got = self.resolve_type(f, ".".join(f.name(k) for k in range(start, p + 1, 2)), p)
                return (got, True) if isinstance(got, Type) else None
            if self.binding(f, f.name(start), start)[0]:
                return None
            got = self.resolve_type(f, ".".join(f.name(k) for k in range(start, p + 1, 2)), p)
            return (got, True) if isinstance(got, Type) else None
        found, ref = self.binding(f, word, p)
        if found:
            t = self.resolve_type(f, ref, p)
            return (t, False) if t else None
        if word[:1].isupper() and not any(word in t.values for t in self.enclosing(f, p)):
            t = self.resolve_type(f, word, p)
            return (t, True) if t else None
        return None

    def on_value(self, f, p, name, i):
        """The function `name` called on the value that ends at token p."""
        got = self.value_type(f, p)
        if not got:
            return None
        t, named = got
        extensions = [] if f.java else self.visible_extensions(f, t, name, i)
        if isinstance(t, Type):
            static_side = named and t.kind != "object" and not t.file.java
            d = self.member(f, t, name, instance=not static_side, static=named or t.file.java)
            if d is not None:
                return None if extensions else d or None
        return self.only(extensions)

    def bare(self, f, name, i):
        """The function a call without a value in front means. Every visible scope is read, since Kotlin passes over one whose
        parameters don't fit the arguments, and those are not compared here."""
        if self.binding(f, name, i)[0]:
            return None
        found = [d for d in f.funs if d.name == name and d.scope and d.scope[0] < i < d.scope[1]]
        receivers = []
        inside, t = self.lambda_receiver(f, i)
        if inside:
            if not isinstance(t, Type):
                return None
            receivers.append((t, False))
        extended = self.extended_here(f, i)
        receivers += [(t, True) for t in ([extended] if extended else []) + list(self.enclosing(f, i))]
        for t, static in receivers:
            if isinstance(t, Type):
                d = self.member(f, t, name, static=static)
                if d is False:
                    return None
                found += [d] if d else []
            if not f.java:
                found += self.visible_extensions(f, t, name, i)
        found += [d for d in f.funs if d.name == name and not d.owner and not d.receiver and not d.scope]
        if name in f.imports:
            package, _, _ = f.imports[name].rpartition(".")
            imported = self.top_funs.get((package, name), [])
            if not imported and (holder := self.one(package)):
                imported = holder.statics.get(name, []) or (holder.members.get(name, []) if holder.kind == "object" or holder.file.java else [])
            if not imported:          # a library's function of the same name
                return None
            found += imported
        for package in [f.package, *f.wild]:
            found += [d for d in self.top_funs.get((package, name), []) if not d.private]
        return self.only(found)

    # --- the uses of one file ----------------------------------------------------
    def use(self, f, i):
        """The declaration the name at token i means. Returns a Type, a Fun or None. False when the token is no use of a type or function."""
        if not f.is_name(i) or i in f.declared:
            return False
        name, prev = f.name(i), f.at(i - 1)
        if prev == "@" and f.at(i - 2) in ("return", "this", "break", "continue", "super"):
            return False
        first = f.code[f.line[i] - 1].lstrip()
        if first.startswith("package "):
            return False
        upper = name[:1].isupper()
        if first.startswith("import "):
            path = [f.name(i)]
            k = i
            while f.at(k - 1) == ".":
                k -= 2
                path.insert(0, f.name(k))
            fqn = ".".join(path)
            if fqn in self.by_fqn:
                return self.one(fqn)
            package, _, _ = fqn.rpartition(".")
            found = self.top_funs.get((package, name), [])
            return min(found, key=lambda d: d.line) if found and len({d.file.path for d in found}) == 1 else False
        j = f.skip_angles(i + 1)
        called = f.at(j) == "(" or (f.at(i + 1) == "{" and prev not in ("else", "try", "finally", "do", "init"))
        if not f.java and name in ("get", "set") and prev != "." and f.at(f.match.get(j, j) + 1) in ("=", "{", ":"):
            return False          # a property's accessor
        referred = prev == "::" and name != "class"
        if not (called or referred or upper):
            return False
        if prev in (".", "?.", "::"):
            p = i - 2
            while f.at(p) in ("!!", "?"):
                p -= 1
            if prev == "::" and (f.at(p) in ("(", ",", "=", "{", "") or not (f.is_name(p) or f.at(p) in (")", "this", "super"))):
                return self.bare(f, name, i)
            if upper:
                got = self.value_type(f, p)
                if got and got[1] and isinstance(got[0], Type):
                    t = got[0].types.get(name)
                    if t:
                        return t
                    if not called:
                        return False
                elif not called:
                    q = [name]
                    k = i
                    while f.at(k - 1) == "." and f.is_name(k - 2):
                        k -= 2
                        q.insert(0, f.name(k))
                    return self.one(".".join(q)) or False
            if not (called or referred):
                return False
            return self.on_value(f, p, name, i)
        if upper:
            if name in f.type_params or name in f.binds and self.binding(f, name, i)[0]:
                return False
            if any(name in t.values or name in t.props for t in self.enclosing(f, i)):
                return False
            t = self.resolve_type(f, name, i)
            if isinstance(t, Type):
                return t
            return self.bare(f, name, i) if called else None
        return self.bare(f, name, i)

    def uses(self, path):
        """([(line, column, length, (path, first line, last line))] of the linked names of a file, how many uses of the project's
        own names it leaves out). The column counts from the line's first character that is no space, in the page's text units."""
        f = self.files.get(path)
        if not f:
            return [], 0
        found, left = [], 0
        for i, word in enumerate(f.tok):
            d = self.use(f, i)
            if d is False:
                continue
            name = word.strip("`")
            if not d:
                left += name in (self.type_names if name[:1].isupper() else self.fun_names)
                continue
            line = f.line[i]
            text = f.lines[line - 1]
            lead = len(text) - len(text.lstrip())
            col = len(text[lead:f.col[i]].encode("utf-16-le")) // 2
            found.append((line, col, len(word.encode("utf-16-le")) // 2, (d.file.path, d.line, max(d.end, d.line))))
        return found, left
