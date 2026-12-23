"""The helper functions a test method calls, listed under its row in "Tested by". A helper of the test's own file shows its code, and
one of another test file shows a link, only when its name and the file's imports leave exactly one declaration. A library call resolves
to no test file, so it never shows. A scan by name like tested_by, not a call graph."""
import re

import lang
from callers import indent, stem
from lang import jvm, python

MAX_HELPERS = 8
TYPE = re.compile(r"(?<![\w.:])(class|interface|object|record|enum)(?![\w])(?:\s+class)?\s*(\w*)")
# A name followed by its arguments or a trailing lambda, or passed by reference
NAME = r"(`[^`]+`|[A-Za-z_]\w*)"
CALL = re.compile(rf"(?<![\w`@$]){NAME}\s*(?:<[\w.<>?, ]*>)?\s*(?=[({{])|::\s*{NAME}")
RECEIVER = re.compile(r"(\w*)[\])}>]?[?!]*\s*(?:\.|::)\s*$")
DECLARES = re.compile(r"(?<![\w.])(?:fun|def|class|new)\s+(?:<[^>]*>\s*)?(?:[\w.<>?, ]+\.)?$")


def blanked(path, lines):
    """The lines without comments and string contents, one for one, so neither counts as a call or ends a body."""
    if path.endswith(".py"):
        return python.code_lines(lines)
    out, in_string, in_comment = [], False, False
    for line in lines:
        began_in_string = in_string
        if in_comment:
            _, closed, line = line.partition("*/")
            in_comment = not closed
        code, in_string = jvm.code_of(line, in_string)
        code = jvm.BLOCK_COMMENT.sub("", code)
        code, opened, _ = code.partition("/*")
        in_comment = in_comment or bool(opened)
        # What follows a closing triple quote at column 0 is no dedent
        out.append(" " * 200 + code if began_in_string and code.strip() else code)
    return out


class Helpers:
    def __init__(self, tested):
        self.tested, self.c = tested, tested.c
        self.found = {}   # key -> one helper, shared by every test that calls it
        self.code_cache, self.decl_cache = {}, {}

    def code(self, path):
        if path not in self.code_cache:
            self.code_cache[path] = blanked(path, self.c.lines(path))
        return self.code_cache[path]

    def end(self, path, fl):
        """The last line of a function: its closing brace, or the last line of an expression body."""
        if path.endswith(".py"):
            return self.c.body_end(path, fl)
        code = self.code(path)
        base, e = indent(code[fl - 1]), jvm.body_end(code, fl)
        while e > fl and (not code[e - 1].strip() or code[e - 1].strip().startswith("@") or indent(code[e - 1]) < base):
            e -= 1
        return e

    def owners(self, path, line_no):
        """(line, name) of the types a line is declared in, innermost first."""
        code = self.code(path)
        out, ind = [], indent(code[line_no - 1])
        for i in range(line_no - 2, -1, -1):
            if not code[i].strip() or indent(code[i]) >= ind:
                continue
            m = TYPE.search(code[i])
            if m:
                out.append((i + 1, m[2] or "Companion"))
                ind = indent(code[i])
        return out

    def declarations(self, path, name):
        """Lines of the functions of this name in a file that are no tests."""
        key = path, name
        if key not in self.decl_cache:
            out = []
            if name.strip("`") in self.c.text(path):
                code = self.code(path)
                for i, t in enumerate(self.c.lines(path), 1):
                    m = self.tested.fun(path, t)
                    # A declaration the blanked line lacks sits in a comment or a string
                    if m and m[1] == name.strip("`") and m[1] in code[i - 1] and not self.tested.is_test_method(path, i, m[1]):
                        out.append(i)
            self.decl_cache[key] = out
        return self.decl_cache[key]

    def extended(self, path, line_no, name):
        """The type an extension function is declared on, or None."""
        m = re.search(rf"\bfun\s+(?:<[^>]*>\s*)?([\w.<>?, ]+)\.{re.escape(name)}\s*\(", self.code(path)[line_no - 1])
        return m[1] if m else None

    def calls(self, path, fl, end):
        """(name, receiver) of each call in a function body, in order. The receiver is None for a bare call."""
        code = self.code(path)
        for i in range(fl, end + 1):
            for m in CALL.finditer(code[i - 1]):
                name, before = m[1] or m[2], code[i - 1][:m.start()]
                if DECLARES.search(before):
                    continue
                if m[2]:
                    before += "::"
                r = RECEIVER.search(before)
                yield name.strip("`"), r[1] if r else None

    # --- resolving one call ------------------------------------------------------
    def own(self, path, name, receiver, at):
        """The declarations of the test's own file a call may mean, overloads together."""
        found = self.declarations(path, name)
        if receiver not in (None, "this", "self", "cls", "super"):
            types = {m[2] for t in self.code(path) for m in TYPE.finditer(t)}
            if receiver not in types:
                found = [d for d in found if self.extended(path, d, name)]
        # The nearest enclosing class wins, as it does for a nested test class
        depth = {d: max((o for o, _ in self.owners(path, d) if o <= at <= self.end(path, o)), default=0) for d in found}
        return [d for d in found if depth[d] == max(depth.values())]

    def supertypes(self, path, at):
        """The names of every type the classes around a line extend or implement, through the test files."""
        seen, queue = set(), [(path, name) for _, name in self.owners(path, at)]
        while queue:
            f, cls = queue.pop()
            text = self.c.text(f)
            if f.endswith(".py"):
                m = re.search(rf"^\s*class\s+{cls}\s*\(([^)]*)\)", text, re.M)
                names = [b.strip().split(".")[-1] for b in m[1].split(",")] if m else []
            else:
                names = jvm.supertypes(text, cls, lang.lang(f))
            for n in names:
                if n and n not in seen:
                    seen.add(n)
                    queue += [(g, n) for g in self.tested.test_files() if stem(g) == n]
        return seen

    def reachable(self, path, at, name, receiver, f, d):
        """Whether the call in `path` can mean the function declared at line d of the test file f."""
        owners = [n for _, n in self.owners(f, d) if n != "Companion"]
        if path.endswith(".py"):
            module = f[:-3].replace("/", ".")
            names = lambda m: module == m.lstrip(".") or module.endswith("." + m.lstrip("."))
            text = self.c.text(path)
            if receiver not in (None, "self", "cls"):
                imports = [f"{a}.{receiver}" for a in re.findall(rf"^\s*from\s+([\w.]+)\s+import\s+.*\b{receiver}\b", text, re.M)]
                imports += re.findall(rf"^\s*import\s+((?:[\w]+\.)*{receiver})\b", text, re.M)
                return not owners and any(names(m) for m in imports) or owners[:1] == [receiver] and receiver in text
            imports = re.findall(rf"^\s*from\s+([\w.]+)\s+import\s+(?:\([^)]*?|.*?)\b{name}\b", text, re.M)
            if imports and receiver is None:
                return not owners and any(names(m) for m in imports)
            return bool(owners) and owners[0] in self.supertypes(path, at)
        package, here = jvm.package_of(self.c.lines(f)), jvm.package_of(self.c.lines(path))
        text = self.c.text(path)
        imported = re.findall(r"^import\s+(?:static\s+)?([\w.]*\w(?:\.\*)?)", text, re.M)
        full = ".".join([package] + owners[::-1]) if package else ".".join(owners[::-1])
        direct = [i for i in imported if i.rsplit(".", 1)[-1] == name]
        if direct:
            return f"{full}.{name}".lstrip(".") in direct
        extension = self.extended(f, d, name)
        visible = lambda pkg, owner: pkg == here or f"{pkg}.*" in imported or f"{pkg}.{owner}" in imported
        if not owners:   # a top-level Kotlin function
            return (receiver is None or bool(extension)) and (package == here or f"{package}.*" in imported)
        if receiver and receiver[:1].isupper():
            return owners[0] == receiver and visible(package, owners[-1])
        if receiver not in (None, "this", "super"):
            return False
        return f"{full}.*" in imported or owners[0] in self.supertypes(path, at)

    def elsewhere(self, path, at, name, receiver):
        """The one declaration of another test file a call means, or None."""
        found = [(f, d) for f in self.tested.test_files() if f != path and lang.adapter(f) is lang.adapter(path)
                 for d in self.declarations(f, name)
                 if not self.c.is_private(f, d) and self.reachable(path, at, name, receiver, f, d)]
        return found[0] if len(found) == 1 else None

    # --- one test ----------------------------------------------------------------
    def add(self, path, fl):
        key = f"h:{path}:{fl}"
        if key not in self.found:
            name = self.tested.fun(path, self.c.lines(path)[fl - 1])[1]
            extended = self.extended(path, fl, name)
            start, end = self.c.annotated_start(path, fl), self.end(path, fl)
            self.found[key] = dict(name=f"{extended}.{name}" if extended else name, owner=".".join([n for _, n in self.owners(path, fl)][::-1]),
                                   path=path, start=start, end=end, gh=f"{self.c.src.repo_url}{path}#L{start}-L{end}")
        return key

    def of(self, path, test_line):
        """([(key, whether the test's own file declares it)] of the helpers to list, how many more there are). The calls of the test come
        first, then those of its file's helpers."""
        keys, queue, seen = [], [test_line], {test_line}
        while queue:
            fl = queue.pop(0)
            for name, receiver in self.calls(path, fl, self.end(path, fl)):
                if self.declarations(path, name):
                    for d in self.own(path, name, receiver, test_line):
                        if d not in seen:
                            seen.add(d)
                            queue.append(d)
                            keys.append((self.add(path, d), True))
                elif fl == test_line and (hit := self.elsewhere(path, fl, name, receiver)):
                    row = self.add(*hit), False
                    if row not in keys:
                        keys.append(row)
        return keys[:MAX_HELPERS], max(len(keys) - MAX_HELPERS, 0)
