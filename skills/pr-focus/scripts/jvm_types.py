"""The types a Kotlin or Java file declares, with their annotations and stored members. A tokenizer and a small parser for
declarations only: function bodies and initializers are skipped by matching their brackets, never read."""
import re
from dataclasses import dataclass, field

TOKEN = re.compile(r'''(?P<comment>//[^\n]*|/\*)|(?P<string>"""(?:.|\n)*?"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')'''
                   r'''|(?P<word>`[^`\n]+`|[A-Za-z_$][\w$]*|\d[\w.]*)|(?P<punct>\S)''')
MODIFIERS = {"public", "internal", "private", "protected", "data", "sealed", "abstract", "open", "inline", "value", "final", "static",
             "inner", "annotation", "override", "lateinit", "const", "transient", "volatile", "strictfp", "synchronized", "native",
             "expect", "actual", "external", "vararg", "crossinline", "noinline", "tailrec", "operator", "infix", "suspend", "default"}
OPEN = {"(": ")", "{": "}", "[": "]", "<": ">"}


@dataclass
class Token:
    text: str
    kind: str
    line: int


@dataclass
class Annotation:
    written_name: str
    args: dict          # {name or "value": [tokens]}
    line: int

    @property
    def name(self):
        return self.written_name.rsplit(".", 1)[-1]


@dataclass
class Type:
    name: str
    args: list = field(default_factory=list)
    nullable: bool = False


@dataclass
class Member:
    name: str
    type: Type
    annotations: list
    line: int
    default: bool = False
    static: bool = False
    transient: bool = False


@dataclass
class Decl:
    name: str
    kind: str                   # class, interface, object, enum, record
    modifiers: set
    annotations: list
    line: int
    path: str = ""
    language: str = ""
    package: str = ""
    imports: list = field(default_factory=list)
    outer: object = None
    supertypes: list = field(default_factory=list)      # [Type]
    members: list = field(default_factory=list)         # stored members only
    body_members: list = field(default_factory=list)    # Kotlin properties declared outside the constructor
    constants: dict = field(default_factory=dict)       # string constants by name
    entries: dict = field(default_factory=dict)         # enum constants, name to line
    companion: dict = field(default_factory=dict)
    type_params: list = field(default_factory=list)

    @property
    def qualified(self):
        prefix = self.outer.qualified if self.outer else self.package
        return f"{prefix}.{self.name}" if prefix else self.name


@dataclass
class File:
    path: str
    language: str
    package: str
    imports: list
    types: list                 # every Decl, nested ones included
    constants: dict
    aliases: dict               # typealias name to Type
    tokens: list
    alias_params: dict = field(default_factory=dict)     # typealias name to its type parameters


def tokenize(text, nested):
    out, pos, line = [], 0, 1
    while True:
        m = TOKEN.search(text, pos)
        if not m:
            return out
        line += text.count("\n", pos, m.start())
        if m.group("comment") == "/*":
            # Kotlin block comments nest, Java's end at the first `*/`
            depth, i = 1, m.end()
            while depth and i < len(text):
                step = re.compile(r"/\*|\*/").search(text, i)
                if not step:
                    i = len(text)
                    break
                depth += (1 if nested else 0) if step.group() == "/*" else -1
                i = step.end()
            end = i
        else:
            end = m.end()
            if not m.group("comment"):
                kind = m.lastgroup
                value = m.group().strip("`") if kind == "word" else m.group()
                out.append(Token(value, kind, line))
        line += text.count("\n", m.start(), end)
        pos = end


class Parser:
    def __init__(self, path, text):
        self.path = path
        self.kotlin = path.endswith(".kt")
        self.t = tokenize(text, self.kotlin)
        self.i = 0
        self.file = File(path, "kotlin" if self.kotlin else "java", "", [], [], {}, {}, self.t)

    def peek(self, k=0):
        j = self.i + k
        return self.t[j].text if j < len(self.t) else ""

    def line(self):
        return self.t[min(self.i, len(self.t) - 1)].line if self.t else 1

    def next(self):
        text = self.peek()
        self.i += 1
        return text

    def balanced(self):
        """Skips the bracketed group that starts here and returns the tokens inside it."""
        opening = self.peek()
        closing = OPEN[opening]
        self.i += 1
        start, depth = self.i, 1
        while self.i < len(self.t):
            x = self.t[self.i].text
            if x == opening:
                depth += 1
            elif x == closing and not (closing == ">" and self.t[self.i - 1].text == "-"):
                depth -= 1
                if not depth:
                    self.i += 1
                    return self.t[start:self.i - 1]
            self.i += 1
        return self.t[start:]

    def qualified_name(self):
        parts = [self.next()]
        while self.peek() == "." and self.peek(1) != "*":
            self.i += 1
            parts.append(self.next())
        return ".".join(parts)

    def annotation(self):
        line = self.line()
        self.i += 1
        name = self.qualified_name()
        if self.peek() == ":":      # a use-site target such as @field:
            self.i += 1
            if self.peek() == "[":
                self.balanced()
                return None
            name = self.qualified_name()
        args = {}
        if self.peek() == "(" and self.t[self.i].line == line:
            for part in split_top(self.balanced()):
                if len(part) > 2 and part[1].text == "=":
                    args[part[0].text] = part[2:]
                else:
                    args["value"] = part
        return Annotation(name, args, line)

    def type(self):
        while self.peek() == "@":
            self.annotation()
        if self.peek() == "(":     # a function type or a bracketed type
            self.balanced()
            if self.peek() == "-" and self.peek(1) == ">":
                self.i += 2
                self.type()
            t = Type("Function")
        else:
            while self.peek() in ("out", "in", "?"):
                if self.next() == "?":
                    while self.peek() in ("extends", "super"):
                        self.i += 1
            if self.peek() == "*":
                self.i += 1
                return Type("*")
            t = Type(self.qualified_name())
            if self.peek() == "<":
                inner = Parser.__new__(Parser)
                for part in split_top(self.balanced()):
                    inner.t, inner.i, inner.kotlin = part, 0, self.kotlin
                    t.args.append(inner.type())
        while self.peek() in ("?", "[", "."):
            if self.peek() == "?":
                self.i += 1
                t.nullable = True
            elif self.peek() == "[":
                self.balanced()
                t = Type("Array", [t])
            else:
                self.i += 1
                if self.peek() == ".":
                    self.i += 2         # a vararg
                else:
                    self.type()
        return t

    def modifiers(self):
        annotations, mods = [], set()
        while True:
            if self.peek() == "@" and self.peek(1) != "interface":
                a = self.annotation()
                if a:
                    annotations.append(a)
            elif self.peek() in MODIFIERS:
                mods.add(self.next())
            elif self.peek() == "enum" and self.peek(1) == "class":
                mods.add(self.next())
            elif self.peek() == "non" and self.peek(1) == "-":
                self.i += 3
            else:
                return annotations, mods

    def parse(self):
        while self.i < len(self.t):
            word = self.peek()
            if word == "package" and not self.file.package:
                self.i += 1
                self.file.package = self.qualified_name()
            elif word == "import":
                self.i += 1
                static = self.peek() == "static"
                if static:
                    self.i += 1
                name = self.qualified_name()
                if self.peek() == "." and self.peek(1) == "*":
                    self.i += 2
                    name += ".*"
                alias = None
                if self.peek() == "as":
                    self.i += 1
                    alias = self.next()
                self.file.imports.append((alias or name.split(".")[-1], name))
            else:
                self.declaration(None)
        return self.file

    def declaration(self, outer):
        """One declaration at file or class level. Anything not understood moves one token on."""
        annotations, mods = self.modifiers()
        word, line = self.peek(), self.line()
        if word in ("class", "interface", "record") and self.peek(1) and re.match(r"[A-Za-z_]", self.peek(1)):
            self.i += 1
            kind = "enum" if "enum" in mods else word
            self.type_declaration(outer, kind, mods, annotations, line)
        elif word == "enum" and not self.kotlin:
            self.i += 1
            self.type_declaration(outer, "enum", mods, annotations, line)
        elif word == "object" and self.kotlin:
            self.i += 1
            companion = "companion" in mods
            if re.match(r"[A-Za-z_]", self.peek()) :
                name = self.next()
            else:
                name = "Companion"
            self.type_declaration(outer, "companion" if companion else "object", mods, annotations, line, name)
        elif word == "companion" and self.kotlin:
            self.i += 1
            mods.add("companion")
            if self.peek() == "object":
                self.i += 1
                name = self.next() if self.peek() not in ("{", ":") else "Companion"
                self.type_declaration(outer, "companion", mods, annotations, line, name)
        elif word == "@" and self.peek(1) == "interface":
            self.i += 2
            self.type_declaration(outer, "interface", mods | {"annotation"}, annotations, line)
        elif word == "typealias" and self.kotlin:
            self.i += 1
            name = self.next()
            if self.peek() == "<":
                for part in split_top(self.balanced()):
                    words = [x.text for x in part if x.kind == "word" and x.text not in ("in", "out")]
                    if words:
                        self.file.alias_params.setdefault(name, []).append(words[0])
            if self.peek() == "=":
                self.i += 1
                self.file.aliases[name] = self.type()
        elif self.kotlin and word in ("val", "var"):
            self.kotlin_property(outer, mods, annotations)
        elif self.kotlin and word == "fun" and self.peek(1) != "interface":
            self.skip_function()
        elif word == "{":
            self.balanced()
        elif not self.kotlin and outer is not None:
            self.java_member(outer, mods, annotations)
        else:
            self.i += 1

    def type_declaration(self, outer, kind, mods, annotations, line, name=None):
        name = name or self.next()
        d = Decl(name, kind, mods, annotations, line, self.path, self.file.language, self.file.package, self.file.imports, outer)
        if kind != "companion":
            self.file.types.append(d)
        if self.peek() == "<":
            for part in split_top(self.balanced()):
                words = [x.text for x in part if x.kind == "word" and x.text not in ("in", "out", "reified")]
                if words:
                    d.type_params.append(words[0])
        if self.kotlin:
            # Only what is written on the header's own line, or leads to `constructor`: a class with no body is followed by the
            # annotations of the next declaration
            header = self.t[self.i - 1].line
            while self.i < len(self.t) and (self.peek() == "constructor" or (self.t[self.i].line == header
                                                                            and (self.peek() == "@" or self.peek() in MODIFIERS))):
                if self.peek() == "@":
                    self.annotation()
                else:
                    self.i += 1
            if self.peek() == "(":
                self.constructor(d, self.balanced())
            if self.peek() == ":":
                self.i += 1
                while True:
                    d.supertypes.append(self.type())
                    if self.peek() == "(":
                        self.balanced()
                    if self.peek() == "by":
                        self.i += 1
                        self.type()
                    if self.peek() != ",":
                        break
                    self.i += 1
        else:
            if kind == "record" and self.peek() == "(":
                self.record_components(d, self.balanced())
            while self.peek() in ("extends", "implements", "permits"):
                keyword = self.next()
                while True:
                    t = self.type()
                    if keyword != "permits":
                        d.supertypes.append(t)
                    if self.peek() != ",":
                        break
                    self.i += 1
        if self.peek() == "where":
            while self.peek() not in ("{", ""):
                self.i += 1
        if self.peek() == "{":
            self.body(d)
        if kind == "companion" and outer is not None:
            outer.constants.update(d.constants)
            outer.companion = d.constants

    def body(self, d):
        self.i += 1
        if d.kind == "enum":
            self.enum_entries(d)
        while self.i < len(self.t) and self.peek() != "}":
            self.declaration(d)
        self.i += 1

    def enum_entries(self, d):
        while self.i < len(self.t) and self.peek() not in ("}", ";"):
            if self.peek() == "@":
                self.annotation()
                continue
            line = self.line()
            word = self.next()
            if re.match(r"[A-Za-z_]", word):
                d.entries[word] = line
            if self.peek() == "(":
                self.balanced()
            if self.peek() == "{":
                self.balanced()
            if self.peek() == ",":
                self.i += 1
            elif self.peek() not in ("}", ";"):
                break
        if self.peek() == ";":
            self.i += 1

    def constructor(self, d, tokens):
        for part in split_top(tokens):
            p = self.sub(part)
            annotations, mods = p.modifiers()
            if p.peek() not in ("val", "var"):
                continue
            p.i += 1
            line, name = p.line(), p.next()
            if p.next() != ":":
                continue
            t = p.type()
            d.members.append(Member(name, t, annotations, line, default=p.peek() == "=",
                                    transient=any(a.name == "Transient" for a in annotations)))

    def record_components(self, d, tokens):
        for part in split_top(tokens):
            p = self.sub(part)
            annotations, _ = p.modifiers()
            t = p.type()
            line, name = p.line(), p.next()
            d.members.append(Member(name, t, annotations, line))

    def sub(self, tokens):
        p = Parser.__new__(Parser)
        p.t, p.i, p.kotlin, p.path, p.file = tokens, 0, self.kotlin, self.path, self.file
        return p

    def kotlin_property(self, outer, mods, annotations):
        self.i += 1
        if self.peek() == "<":
            self.balanced()
        line = self.line()
        if self.peek() == "(":
            self.balanced()
            return
        name = self.qualified_name()
        t = None
        if self.peek() == ":":
            self.i += 1
            t = self.type()
        value = None
        if self.peek() == "=":
            self.i += 1
            if self.i < len(self.t) and self.t[self.i].kind == "string":
                value = self.next()
        if "const" in mods and value is not None:
            (outer.constants if outer else self.file.constants)[name] = unquote(value)
            return
        computed = self.peek() == "get" and self.peek(1) == "("
        if outer is not None and t is not None and outer.kind not in ("companion", "object", "interface") and not computed:
            outer.body_members.append(Member(name, t, annotations, line,
                                             transient=any(a.name == "Transient" for a in annotations)))
        self.skip_expression()

    def skip_expression(self):
        """Past an initializer or an accessor, up to the enclosing brace or the next declaration."""
        last = self.t[self.i - 1].line if self.i else 0
        starts = MODIFIERS | {"val", "var", "fun", "class", "object", "interface", "companion", "enum", "init", "typealias", "@"}
        while self.i < len(self.t):
            x = self.peek()
            if x == "}" or (self.t[self.i].line > last and x in starts):
                return
            if x in ("(", "{", "["):
                self.balanced()
                last = self.t[self.i - 1].line
            else:
                last = self.t[self.i].line
                self.i += 1

    def skip_function(self):
        self.i += 1
        while self.i < len(self.t) and self.peek() != "(":
            self.i += 1
        if self.i < len(self.t):
            self.balanced()
        if self.peek() == ":":
            self.i += 1
            self.type()
        if self.peek() == "{":
            self.balanced()
        elif self.peek() == "=":
            self.i += 1
            self.skip_expression()

    def java_member(self, outer, mods, annotations):
        if self.peek() == "<":
            self.balanced()
        if not re.match(r"[A-Za-z_]", self.peek()):
            self.i += 1
            return
        if self.peek(1) == "(" or self.peek(1) == "{":      # a constructor, a compact one included
            self.i += 1
            self.java_method_rest()
            return
        t = self.type()
        line, name = self.line(), self.next()
        if self.peek() == "(":
            self.java_method_rest()
            return
        while True:
            default = False
            if self.peek() == "[":
                self.balanced()
                t = Type("Array", [t])
            if self.peek() == "=":
                default = True
                self.i += 1
                start = self.i
                while self.peek() not in (";", ",", ""):
                    if self.peek() in ("(", "{", "["):
                        self.balanced()
                    elif self.peek() == "<" and self.opens_type_arguments():
                        self.balanced()
                    else:
                        self.i += 1
                value = self.t[start:self.i]
                # A field of an interface is a constant whether or not it says so
                if ({"static", "final"} <= mods or outer.kind == "interface") and len(value) == 1 and value[0].kind == "string":
                    outer.constants[name] = unquote(value[0].text)
            outer.members.append(Member(name, t, annotations, line, default=default, static="static" in mods or outer.kind == "interface",
                                        transient="transient" in mods or any(a.name == "Transient" for a in annotations)))
            if self.peek() != ",":
                break
            self.i += 1
            line, name = self.line(), self.next()
        if self.peek() == ";":
            self.i += 1

    def opens_type_arguments(self):
        """Whether the `<` here follows `new Some.Type` or the dot of a generic method call, and is no comparison."""
        if self.peek(-1) in (".", "new"):
            return True
        k = 1
        while self.i - k >= 0 and self.t[self.i - k].kind == "word":
            before = self.peek(-k - 1)
            if before == "new":
                return True
            if before != ".":
                break
            k += 2
        return False

    def java_method_rest(self):
        if self.peek() == "(":
            self.balanced()
        while self.peek() not in ("{", ";", ""):
            self.i += 1
        if self.peek() == "{":
            self.balanced()
        else:
            self.i += 1


def split_top(tokens):
    """The tokens split at the commas that are not inside brackets."""
    parts, cur, depth = [], [], 0
    for k, x in enumerate(tokens):
        if x.text in ("(", "{", "[", "<"):
            depth += 1
        elif x.text in (")", "}", "]") or (x.text == ">" and not (k and tokens[k - 1].text == "-")):
            depth -= 1
        if x.text == "," and depth <= 0:
            parts.append(cur)
            cur = []
        else:
            cur.append(x)
    return [p for p in parts + [cur] if p]


def unquote(s):
    return s[3:-3] if s.startswith('"""') else s[1:-1]


def parse(path, text):
    return Parser(path, text).parse()
