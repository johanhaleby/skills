"""The tests that name an excerpted function, found by name and receiver in the test files at the head, for the "Tested by" section of a card.
A scan and not a call graph: a test that reaches the code any other way is not listed, and one that only shares a name may be. The
content file names such a test under `named_tests` once a reader has read it. The class name of a controller finds the API tests of an
endpoint, since an API test calls a URL and never the controller's method."""
import posixpath
import re

import helpers as helpers_mod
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
        self.helpers = helpers_mod.Helpers(self)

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
        return any(TEST_MARK.search(t) for t in L[self.c.annotated_start(path, fun_line) - 1:fun_line])

    def named(self, path, name, line=None):
        """The line of the test method the content file names under `named_tests`. ValueError when the head has no such single test."""
        # A path such as ./x would exist and still not match the scan's row for the same test
        if posixpath.normpath(path) != path or not self.src.exists(path):
            raise ValueError(f"{path} is not at the head")
        if not (path.endswith((".kt", ".java", ".py")) and lang.is_test(path)):
            raise ValueError(f"{path} is not a Kotlin, Java or Python test file")
        name = name.strip("`")
        at = [i for i, t in enumerate(self.c.lines(path), 1) if (m := self.fun(path, t)) and m[1] == name and self.is_test_method(path, i, name)]
        if line is not None:
            at = [i for i in at if i == line]
        if not at:
            raise ValueError(f"{path} has no test method {name!r}" + ("" if line is None else f" at line {line}"))
        if len(at) > 1:
            raise ValueError(f"{path} has {len(at)} test methods {name!r}, at lines {', '.join(map(str, at))}. Add `line` with one of them")
        return at[0]

    def site(self, path, fun_line, name, lines):
        """The row of one test method. `lines` are its calls to the code, none for a test the reader named."""
        key = f"t:{path}:{fun_line}:{min(lines, default='named')}"
        if key not in self.cache:
            # Only the lines around the calls, since a test is long and the page carries one excerpt for every test it lists
            if lines:
                s0, e0 = self.c.excerpt(path, fun_line, lines)
                s = max(s0, min(lines) - CONTEXT_BEFORE)
                e = min(e0, max(lines) + CONTEXT_AFTER, s + MAX_EXCERPT - 1)
            else:
                s = self.c.annotated_start(path, fun_line)
                e = min(self.c.body_end(path, fun_line), s + MAX_EXCERPT - 1)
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

    def for_card(self, path, sym, def_line, chain, receiver=None, named=()):
        """The `tests` of a card: items [key, group, via] with at most MAX_* of each group, the totals before the caps, and how many are hidden.
        `chain` is the keys of the callers the card already shows, which `self.c.sites` holds, nearest first. `named` is the look's
        `named_tests`, listed first unless the scan already shows the same test. A `sym` of None runs no scan and lists those alone."""
        items, seen = [], set()
        groups = {"direct": [], "through": [], "controller": []}
        if sym and not self.c.is_private(path, def_line):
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
        entry = bool(sym and self.c.entry_of(path, def_line))
        if entry:
            shown = {p for p, _ in seen}
            groups["controller"] = [[k, "controller", None] for k in self.controller_tests(path) if self.cache[k]["path"] not in shown]
        caps = {"direct": MAX_DIRECT, "through": MAX_THROUGH, "controller": MAX_CONTROLLER}
        for name, g in groups.items():
            items += g[:caps[name]]
        shown, picked = {self.test_of(k) for k, _, _ in items}, {}
        for t in named:
            fl = self.named(t["path"], t["method"], t.get("line"))
            if (t["path"], str(fl)) not in shown:
                k = self.site(t["path"], fl, t["method"].strip("`"), [])
                picked[self.test_of(k)] = [k, "named", t.get("how")]
        # A named test the caps hid moves to the named group, so it counts once
        groups = {name: [x for x in g if self.test_of(x[0]) not in picked] for name, g in groups.items()}
        # A file row for naming the controller says nothing more than a named test of that file
        named_files = {p for p, _ in picked}
        groups["controller"] = [x for x in groups["controller"] if self.cache[x[0]]["path"] not in named_files]
        groups["named"] = list(picked.values())
        items = groups["named"] + [x for x in items if x in groups[x[1]]]
        total = sum(len(g) for g in groups.values())
        for k, _, _ in items:
            site = self.sites[k] = self.cache[k]
            if site["kind"] == "test" and "helpers" not in site:
                site["helpers"], site["helpers_more"] = self.helpers.of(site["path"], site["method"]["fl"])
        counts = {}
        for g in groups.values():
            for k, _, _ in g:
                lv = self.cache[k]["level"]
                counts[lv] = counts.get(lv, 0) + 1
        return dict(items=items, total=total, more=total - len(items), counts=counts, entry=entry)

    def test_of(self, key):
        """(file, test method line), what a test is whichever call line a card shows it at."""
        s = self.cache[key]
        return s["path"], key.split(":")[-2] if s["kind"] == "test" else None

    def order(self, key):
        s = self.cache[key]
        return LEVEL_ORDER[s["level"]], s["path"], s["start"]
