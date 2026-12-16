"""The tests that name an excerpted function, found by name and receiver in the test files at the head, for the "Tested by" section of a card.
A scan and not a call graph: a test that reaches the code any other way is not listed, and one that only shares a name may be. The class
name of a controller finds the API tests of an endpoint, since an API test calls a URL and never the controller's method."""
import re

import lang
import tests as tests_mod
from callers import indent, stem

MAX_DIRECT, MAX_THROUGH, MAX_CONTROLLER = 6, 4, 3
CONTEXT_BEFORE, CONTEXT_AFTER, MAX_EXCERPT = 3, 2, 12
# The most lines of one test method the page embeds for "Show the whole test". Most tests are far shorter, and the cap keeps one
# generated or table-driven test from adding the page size of a whole file. The lines past it stay on GitHub.
MAX_WHOLE = 120
TEST_MARK = re.compile(r"@(?:Test|ParameterizedTest|RepeatedTest|TestFactory)\b")
# A Kotlin test is often named in backticks with spaces, which the callers scan does not read as a function
BACKTICK_FUN = re.compile(r"^(\s*)(?:@[\w.:]+(?:\([^)]*\))?\s+)*(?:\w+\s+)*fun\s+`([^`]+)`\s*\(")
LEVEL_ORDER = {"api": 0, "integration": 1, "unit": 2}


class TestedBy:
    __test__ = False   # a name that starts with Test, which pytest would otherwise collect

    def __init__(self, callers):
        self.c, self.src = callers, callers.src
        self.files = None
        self.sites = {}   # the sites some card shows
        self.cache = {}   # every site built, shown or not
        self.levels = {}

    def test_files(self):
        if self.files is None:
            self.files = [f for f in self.src.all_files() if lang.is_code(f) and lang.is_test(f) and getattr(lang.syntax(f), "CALLERS", True)]
            self.src.preload(self.files)
        return self.files

    def level(self, path):
        if path not in self.levels:
            self.levels[path] = tests_mod.level_of(path, self.c.text(path))
        return self.levels[path]

    # --- reading a test -----------------------------------------------------------
    def fun(self, path, text):
        m = self.c.fun(path, text)
        if m or not path.endswith(".kt"):
            return m
        b = BACKTICK_FUN.match(text)
        return (len(b.group(1)), b.group(2)) if b else None

    def method_at(self, path, line_no):
        """(line, name) of the innermost function whose body holds a line, at any indent, so a method of a nested test class counts."""
        L = self.c.lines(path)
        ind = indent(L[line_no - 1])
        for i in range(line_no - 1, -1, -1):
            m = self.fun(path, L[i])
            if m and m[0] < ind and self.c.body_end(path, i + 1) >= line_no:
                return i + 1, m[1]
        return None

    def is_test_method(self, path, fun_line, name):
        if path.endswith(".py"):
            return name.startswith("test")
        L = self.c.lines(path)
        for i in range(fun_line - 1, max(-1, fun_line - 7), -1):
            if TEST_MARK.search(L[i]):
                return True
            if i < fun_line - 1 and not L[i].strip().startswith("@"):
                break
        return False

    def site(self, path, fun_line, name, lines):
        key = f"t:{path}:{fun_line}:{min(lines)}"
        if key not in self.cache:
            s0, e0 = self.c.excerpt(path, fun_line, lines)
            # Only the lines around the calls, since a test is long and the page carries one excerpt for every test it lists
            s = max(s0, min(lines) - CONTEXT_BEFORE)
            e = min(e0, max(lines) + CONTEXT_AFTER, s + MAX_EXCERPT - 1)
            # The method from its annotation to its closing brace, cut at the cap but never above the last line the excerpt shows
            m0, m1 = self.c.annotated_start(path, fun_line), self.c.body_end(path, fun_line)
            self.cache[key] = dict(kind="test", name=name, cls=stem(path), path=path, lines=sorted(set(lines)), within=[], start=s, end=e,
                                   text="\n".join(self.c.lines(path)[s - 1:e]), entry=None, level=self.level(path), calls=[],
                                   gh=f"{self.src.repo_url}{path}#L{s}-L{e}",
                                   method=dict(fl=fun_line, start=m0, end=m1, shown=max(min(m1, m0 + MAX_WHOLE - 1), e)))
        return key

    def tests_calling(self, sym, def_path, def_line, receiver=None):
        """{key: call lines} of the test methods that call sym, or a helper of their own file that calls it."""
        found = {}
        for f, i in self.c.call_lines(sym, def_path, def_line, receiver, files=self.test_files()):
            m = self.method_at(f, i)
            if not m:
                continue
            if self.is_test_method(f, *m):
                found.setdefault((f, m[0], m[1]), []).append(i)
                continue
            # A helper: the tests of its own file that call it, one hop
            for g, j in self.c.call_lines(m[1], f, m[0], files=[f]):
                n = self.method_at(g, j)
                if n and self.is_test_method(g, *n):
                    found.setdefault((g, n[0], n[1]), []).append(j)
        return {self.site(f, fl, name, lines): lines for (f, fl, name), lines in found.items()}

    # --- one card --------------------------------------------------------------------
    def controller_tests(self, path):
        """API test files that hold the controller's class name as a whole word, as file sites."""
        name = stem(path)
        word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
        out = []
        for f in self.test_files():
            if self.level(f) != "api" or not word.search(self.c.text(f)):
                continue
            L = self.c.lines(f)
            n = next(i for i, t in enumerate(L, 1) if word.search(t))
            s, e = max(1, n - 3), min(len(L), n + 20)
            key = f"t:{f}:file"
            self.cache.setdefault(key, dict(kind="file", name=stem(f), cls=stem(f), path=f, lines=[n], within=[], start=s, end=e,
                                            text="\n".join(L[s - 1:e]), entry=None, level="api", calls=[],
                                            gh=f"{self.src.repo_url}{f}#L{s}-L{e}"))
            out.append(key)
        return sorted(out)

    def for_card(self, path, sym, def_line, chain, receiver=None):
        """The `tests` of a card: items [key, group, via] with at most MAX_* of each group, the totals before the caps, and how many are hidden.
        `chain` is the keys of the callers the card already shows, which `self.c.sites` holds, nearest first."""
        items, seen = [], set()
        groups = {"direct": [], "through": [], "controller": []}
        if not self.c.is_private(path, def_line):
            for k in sorted(self.tests_calling(sym, path, def_line, receiver), key=self.order):
                seen.add(self.test_of(k))
                groups["direct"].append([k, "direct", None])
        walked, queue = set(), list(chain)
        while queue:
            k = queue.pop(0)
            if k in walked:
                continue
            walked.add(k)
            s = self.c.sites[k]
            queue.extend(s["calls"])
            if self.c.is_private(s["path"], s["fl"]):
                continue
            via = f'{s["cls"]}.{s["name"]}'
            for t in sorted(self.tests_calling(s["name"], s["path"], s["fl"]), key=self.order):
                if self.test_of(t) not in seen:
                    seen.add(self.test_of(t))
                    groups["through"].append([t, "through", via])
        if self.c.entry_of(path, def_line):
            shown = {p for p, _ in seen}
            groups["controller"] = [[k, "controller", None] for k in self.controller_tests(path) if self.cache[k]["path"] not in shown]
        caps = {"direct": MAX_DIRECT, "through": MAX_THROUGH, "controller": MAX_CONTROLLER}
        total = sum(len(g) for g in groups.values())
        for name, g in groups.items():
            items += g[:caps[name]]
        for k, _, _ in items:
            self.sites[k] = self.cache[k]
        counts = {}
        for g in groups.values():
            for k, _, _ in g:
                lv = self.cache[k]["level"]
                counts[lv] = counts.get(lv, 0) + 1
        return dict(items=items, total=total, more=total - len(items), counts=counts, entry=bool(groups["controller"]) or bool(self.c.entry_of(path, def_line)))

    def test_of(self, key):
        """(file, test method line), what a test is whichever call line a card shows it at."""
        s = self.cache[key]
        return s["path"], key.split(":")[-2] if s["kind"] == "test" else None

    def order(self, key):
        s = self.cache[key]
        return LEVEL_ORDER[s["level"]], s["path"], s["start"]
