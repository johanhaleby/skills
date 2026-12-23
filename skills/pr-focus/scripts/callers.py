"""Where an excerpted function is called from, found by name in the main code at the head, up to the endpoint, listener
or job that starts it. Matching is by name and receiver, so it is a scan and not a call graph: the page says so, and
a name declared in several classes needs a receiver pattern in the content file."""
import os
import re

import lang
from lang import jvm

MAX_CALLERS, MAX_DEPTH, WHOLE_BLOCK, MAX_INFERRED = 10, 8, 45, 40


def stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def indent(t):
    return len(t) - len(t.lstrip())


class Callers:
    def __init__(self, src):
        self.src = src
        self.files = [f for f in src.main_code_files() if getattr(lang.syntax(f), "CALLERS", True)]
        src.preload(self.files)
        self.sites, self.calls = {}, {}
        self.texts = {}
        self.declared = {}
        for f in self.files:
            adapter = lang.syntax(f)
            for t in src.lines(f):
                m = adapter.fun(f, t)
                if m:
                    self.declared.setdefault((adapter, m[1]), set()).add(f)

    # --- reading declarations -------------------------------------------------
    def fun(self, path, text):
        return lang.syntax(path).fun(path, text)

    def val(self, path, text):
        return lang.syntax(path).val(path, text)

    def lam(self, path, text):
        return lang.syntax(path).lam(path, text)

    def lines(self, path):
        return self.src.lines(path)

    def text(self, path):
        if path not in self.texts:
            self.texts[path] = "\n".join(self.lines(path))
        return self.texts[path]

    def is_private(self, path, line_no):
        return lang.syntax(path).is_private(self.lines(path)[line_no - 1])

    def enclosing(self, path, line_no):
        """The function, or class-level property, whose body holds a line, and the named lambda inside it that holds the line, if any."""
        L = self.lines(path)
        ind = indent(L[line_no - 1])
        within, prop = None, None
        for i in range(line_no - 1, -1, -1):
            f, v, lam = self.fun(path, L[i]), self.val(path, L[i]), self.lam(path, L[i])
            if f and f[0] > 4 and f[0] < ind and within is None and self.body_end(path, i + 1) >= line_no:
                within = f[1]
                continue
            if f and f[0] <= 4 and (f[0] < ind or i == line_no - 1) and (prop is None or f[0] < prop[4]):
                return i + 1, f[1], True, within
            if v and prop is None and v[0] <= 4 and v[0] < ind:
                prop = (i + 1, v[1], False, within, v[0])
            if lam and within is None and lam[0] < ind and self.body_end(path, i + 1) >= line_no:
                within = lam[1]
            if lang.syntax(path).TYPE_LINE.match(L[i]):
                break
        return prop[:4] if prop else None

    def entry_of(self, path, fun_line):
        return lang.syntax(path).entry_of(self.lines(path), fun_line)

    def body_end(self, path, start):
        return lang.syntax(path).body_end(self.lines(path), start)

    def annotated_start(self, path, fun_line):
        """The first line of a function's annotations, or the function's own line when it has none."""
        L = self.lines(path)
        if path.endswith((".kt", ".java")):
            return jvm.annotated_start(L, fun_line)
        s = fun_line
        while s > 1 and L[s - 2].strip().startswith("@"):
            s -= 1
        return s

    def excerpt(self, path, fun_line, call_lines):
        s = self.annotated_start(path, fun_line)
        e = self.body_end(path, fun_line)
        if e - s + 1 > WHOLE_BLOCK:
            s, e = max(s, min(call_lines) - 12), min(e, max(call_lines) + 10)
        return s, e

    def names_of(self, path):
        """The class name and the interfaces it implements, the names a caller uses for it."""
        text = "\n".join(self.lines(path))
        cls = stem(path)
        return [cls] + lang.syntax(path).supertypes(text, cls, lang.lang(path))

    # --- finding calls ----------------------------------------------------------
    def call_lines(self, sym, def_path, def_line, receiver=None, files=None):
        """Lines that call or read sym, outside its own declaration, comments and imports. `files` replaces the main code as the files to
        search, which is how the tests are scanned while a name stays ambiguous by the declarations in the main code."""
        adapter = lang.syntax(def_path)
        names = self.names_of(def_path)
        d = os.path.dirname(def_path)
        is_fun = bool(self.fun(def_path, self.lines(def_path)[def_line - 1]))
        top_level = is_fun and adapter.is_top_level(def_path, self.lines(def_path)[def_line - 1])
        e = re.escape(sym)
        if receiver:
            other = same = re.compile(receiver)
        elif sym.isupper():
            other = same = re.compile(rf"\b{e}\b")
        elif is_fun:
            same = re.compile(rf"(?<![\w])(?:\.\s*)?{e}\s*[({{<]|::{e}\b")
            if len(self.declared.get((adapter, sym), ())) > 1:
                words = [w for n in names for w in [n[j:] for j in range(len(n)) if n[j].isupper()]]
                rcv = "|".join(sorted({w[0].lower() + w[1:] for w in words} | set(words), key=len, reverse=True))
                other = re.compile(rf"\b\w*(?:{rcv})\s*\.\s*{e}\s*[({{<]|::{e}\b")
            else:
                other = re.compile(rf"\.{e}\s*[({{<]|::{e}\b")
        else:
            other = re.compile(rf"\.{e}\b|::{e}\b")
            same = re.compile(rf"(?<![\w]){e}\b")
        decl = adapter.declaration_of_symbol(sym)
        out = []
        # Every pattern built here holds the symbol itself, so a file or a line without it cannot match. A receiver pattern
        # comes from the content file and need not.
        needle = "" if receiver else sym
        for f in ([def_path] if self.is_private(def_path, def_line) else [f for f in (self.files if files is None else files) if lang.adapter(f) is adapter]):
            text = self.text(f)
            if needle not in text:
                continue
            bare = False
            if f != def_path:
                bare = is_fun and top_level and re.search(rf"\b{e}\b", text) or is_fun and adapter.imports_member(text, sym)
                if not bare and not any(n in text and re.search(rf"\b{n}\b", text) for n in names) and os.path.dirname(f) != d:
                    continue
            pat = same if f == def_path or bare else other
            code = adapter.code_lines(self.lines(f)) if hasattr(adapter, "code_lines") else None
            for i, t in enumerate(self.lines(f), 1):
                if needle not in t or t.strip().startswith(adapter.NOT_CODE) or (f == def_path and i == def_line):
                    continue
                if pat.search(decl.sub("", code[i - 1] if code else adapter.strip_line(t))):
                    out.append((f, i))
        return out

    def sites_for(self, sym, def_path, def_line, depth=1, seen=frozenset(), receiver=None):
        """Keys of the functions that call sym, one per function however many lines in it do, each with its own callers."""
        found = {}
        for f, i in self.call_lines(sym, def_path, def_line, receiver):
            enc = self.enclosing(f, i)
            if not enc:
                continue
            fl, name, is_fun, within = enc
            if f == def_path and fl == def_line:
                continue
            g = found.setdefault(f"{f}:{fl}<{def_path}:{def_line}", dict(path=f, fl=fl, name=name, is_fun=is_fun, lines=[], within=[]))
            g["lines"].append(i)
            if within and within not in g["within"]:
                g["within"].append(within)
        keys = []
        for key, g in list(found.items())[:MAX_CALLERS]:
            keys.append(key)
            if key in self.sites:
                continue
            f, fl = g["path"], g["fl"]
            s, e = self.excerpt(f, fl, g["lines"])
            entry = self.entry_of(f, fl) if g["is_fun"] else None
            self.sites[key] = dict(name=g["name"], fl=fl, cls=stem(f), path=f, lines=g["lines"], within=g["within"],
                                   start=s, end=e, text="\n".join(self.lines(f)[s - 1:e]), entry=entry,
                                   gh=f"{self.src.repo_url}{f}#L{s}-L{e}", calls=[])
            if not entry and depth < MAX_DEPTH and g["is_fun"] and (f, g["name"]) not in seen:
                if (f, fl) not in self.calls:
                    self.calls[(f, fl)] = self.sites_for(g["name"], f, fl, depth + 1, seen | {(f, g["name"])})
                self.sites[key]["calls"] = self.calls[(f, fl)]
        return keys

    def tree_size(self, keys, seen=None):
        """How many call sites a list of caller keys leads to, each counted once."""
        seen = set() if seen is None else seen
        for k in keys:
            if k not in seen:
                seen.add(k)
                self.tree_size(self.sites[k]["calls"], seen)
        return len(seen)

    def inferred_for_excerpt(self, path, start, end, limit=MAX_INFERRED):
        """Callers of the function an excerpt opens with. A name so common that its tree passes `limit` sites says
        nothing about this function, so that tree is dropped and an explicit `callers` in the content file asks for it."""
        sym = self.symbol_at(path, start, end)
        if not sym:
            return []
        sites, calls = dict(self.sites), dict(self.calls)
        keys = self.for_excerpt(path, sym, start, end)
        if self.tree_size(keys) > limit:
            self.sites, self.calls = sites, calls
            return []
        return keys

    def symbol_at(self, path, start, end):
        """The function an excerpt opens with, when it starts at a declaration. KDoc, Javadoc, comments, blank lines
        and annotations may come first, of any length. A first code line that declares nothing gives None."""
        lines = self.lines(path)
        for i in range(start, end + 1):
            m = self.fun(path, lines[i - 1])
            if m:
                return m[1]
            t = lines[i - 1].strip()
            if not t or t.startswith(lang.syntax(path).NO_SYMBOL):
                continue
            return None
        return None

    def def_line(self, path, sym, start, end):
        for i in range(start, end + 1):
            if lang.syntax(path).defines(path, self.lines(path)[i - 1], sym):
                return i
        return start

    def for_excerpt(self, path, sym, start, end, receiver=None):
        """Caller keys for one excerpt. An entry point itself has none: the call starts there."""
        dl = self.def_line(path, sym, start, end)
        if self.entry_of(path, dl):
            return []
        return self.sites_for(sym, path, dl, receiver=receiver)
