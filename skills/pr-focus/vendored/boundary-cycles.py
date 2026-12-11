#!/usr/bin/env python3
"""Report the dependency cycles a change adds between boundaries.

A boundary is a bounded context, a service package or a feature folder, named by
a path glob whose last `*` captures it, such as `**/com/example/bc/*`. The script
reads the import graph between boundaries at two revisions and classifies every
boundary edge the head adds:

    new_cycle   the two ends were in no common cycle at base and are at head
    new_mutual  the two ends already shared a cycle at base, and the reverse edge
                exists at head, so the two now depend on each other directly
    deepens     the two ends already shared a cycle at base, with no reverse edge

The first two are findings. `deepens` is reported and is not one, because a
large repository can hold one cycle through most of its boundaries, and
flagging every edge inside it would flag almost every change.

An import graph cannot see the cycle that matters most, a name one boundary
holds that only another boundary decides. `vocabulary_candidates` lists the
constants a change adds to one boundary that another boundary references, ranked
by whether their words name the other boundary's types. Whether a candidate is
foreign vocabulary is a judgment the reviewer makes.


    python3 boundary-cycles.py --boundary GLOB [--boundary GLOB ...]
        [--base REF] [--head REF] [--repo DIR] [--format json|mermaid]
        [--confirm NAME ...]
    python3 boundary-cycles.py --detect [--head REF] [--repo DIR]

Globs given together form one run, and a file two of them match is an error.
A TypeScript import is followed when it is relative or matches a tsconfig `paths`
alias, with an inherited `baseUrl` and a relative `extends`. A Java or Kotlin import
links to the files of its package that declare the name it imports, and a wildcard
import to those declaring a name the file uses. A Java or Kotlin file also depends on
the files of its own package that declare a name it uses.
Imports and references are read from code only. Comments and the bodies of string,
template, regular expression, text block and raw string literals are skipped, and
code inside a template's `${}` is read.
`--detect` prints the runs it finds, plus container suggestions: JVM feature
packages that hold only feature subpackages, each with the glob for a nested run
it did not start itself. Test sources never count.

Limits:
  - A bare package import is not followed, a sibling workspace package included, so
    a cycle that runs through one is not reported.
  - Tsconfig `references`, `rootDirs` and an `extends` that names a package are not
    read.
  - A specifier is read only when it is a quoted string, so `require(name)` or an
    `import()` of a template literal adds no edge.
  - An import path that names no tracked file, such as a `./b.js` import of `b.ts`
    or a generated module, still links to the boundary its path points into.
  - Whether a slash starts a regular expression or divides is a guess from the code
    before it, and an apostrophe in JSX text opens a string to the end of its line.
    A wrong guess, or a literal form the scanner does not know, can hide or invent
    an edge, in that file only.
  - A reference to a vocabulary candidate is matched by name, so a TypeScript or Kotlin
    local variable spelled like another boundary's top-level constant counts as one.
  - A Java or Kotlin import resolves by package name, against the declarations that
    start at column 0. The classpath, reflection, dependency injection, generated
    sources and a fully qualified name used without an import are not seen.

Exit 0 when the analysis completes, whatever it finds, 2 on a usage or git error.
Standard library only.
"""

import argparse
import fnmatch
import json
import posixpath
import re
import sys
from collections import Counter, defaultdict, deque

import unpiped

JVM_EXTENSIONS = (".java", ".kt")
TS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
SOURCE_EXTENSIONS = JVM_EXTENSIONS + TS_EXTENSIONS
TS_RESOLVE_SUFFIXES = ("",) + TS_EXTENSIONS + tuple("/index" + e for e in TS_EXTENSIONS)
# ArchUnit tests import with DoNotIncludeTests, so a test that reaches a
# sibling context is no cycle there. The same holds here.
TEST_SEGMENTS = {"test", "tests", "integrationtest", "webtest", "testfixtures",
                 "__tests__", "__mocks__"}
JVM_SOURCE_ROOT = re.compile(r"(?:^|/)src/main/(?:java|kotlin)/")
DETECT_DIR_NAMES = {"bc", "feature", "features"}
SERVICE_DIR_NAMES = {"service", "services"}
FEATURE_DIR_NAMES = {"feature", "features"}

# Where a comment or literal can open, and how far the body of each runs
JS_TOKEN = re.compile(r"//|/\*|[/'\"`{}]")
JVM_TOKEN = re.compile(r'//|/\*|"""|[\'"]')
COMMENT_MARK = re.compile(r"/\*|\*/")
QUOTED_BODY = {quote: re.compile(r"(?:\\[\s\S]|[^\\\n{}])*".format(quote)) for quote in "'\""}
REGEX_BODY = re.compile(r"(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])*")
# A slash after one of these words starts a regular expression, after any other word it divides
REGEX_KEYWORDS = {"await", "case", "delete", "do", "else", "in", "instanceof", "new", "of",
                  "return", "throw", "typeof", "void", "yield"}
TEMPLATE_BODY = re.compile(r"(?:\\[\s\S]|\$(?!\{)|[^\\`$])*")
TEXT_BLOCK_BODY = re.compile(r'(?:\\[\s\S]|"(?!"")|[^"\\])*')
RAW_STRING_BODY = re.compile(r'(?:"(?!"")|[^"])*')

PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.M)
JVM_IMPORT = re.compile(
    r"^\s*import\s+(?:static\s+)?([\w.]+?)(?:\.\*)?(?:\s+as\s+\w+)?\s*;?\s*$")
# A Gradle source set such as integrationTest or testFixtures, not attestation or latest
TEST_SOURCE_SET = re.compile(r"(?:^test|Test)(?:[A-Z]|$)")
# Matched on code_view text, where a specifier is a quoted run of blanks
TS_IMPORT = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)(['"])( +)\1""")
# The call is matched on code_view text and the package read from the original string after it
ARCHUNIT_SLICES = re.compile(r'slices\(\)\s*\.matching\(\s*"')
ARCHUNIT_PACKAGE = re.compile(r'"([\w.]+)\.\(\*\)\.\."')
STATIC_CONSTANT = re.compile(
    r"\b(?:static\s+final|final\s+static|val|export\s+const)\s+"
    r"(?:[\w<>\[\],.? ]+?\s+)?([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\s*[=:]")
ENUM_HEAD = re.compile(r"\benum\s+(?:class\s+)?(\w+)[^{]*\{")
ENUM_ENTRY = re.compile(r"(?:^|,)\s*(?:@\w+(?:\([^)]*\))?\s*)*([A-Z][A-Z0-9_]{2,})\s*(?=[,;(={}]|$)")
# A JVM declaration at column 0, which formatting reserves for top-level ones, and the
# name an import or a same-package reference uses for it
TOP_LEVEL_DECLARATION = re.compile(
    r"^(?:@\w+(?:\([^)\n]*\))?\s+|[a-z]+\s+)*"
    r"(?:class|interface|@interface|enum|record|object|typealias|fun|val|var)\s+"
    r"(?:<[^>\n]*>\s*)?(?:[\w.<>?,]+\.)?(\w+)", re.M)
TYPE_DECLARATION = re.compile(
    r"\b(?:class|interface|enum|record|object)\s+([A-Z]\w*)")
COMPANION = re.compile(r"\bcompanion\s+object\b(?:\s+\w+)?")
CAMEL_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
IDENTIFIER = re.compile(r"\b[A-Za-z_]\w*\b")


class GitError(Exception):
    pass


def code_view(text, extension):
    """The text with comments and the insides of literals blanked, at the same offsets.

    Every character that is not whitespace becomes a space and every delimiter of a
    literal stays, so a line keeps its length and number, and a quoted specifier is a
    quoted run of blanks that can be read back from the original text.
    """
    if extension in JVM_EXTENSIONS:
        spans = jvm_literal_spans(text, kotlin=extension == ".kt")
    else:
        spans = js_literal_spans(text)
    pieces, last = [], 0
    for start, end in spans:
        pieces += [text[last:start], re.sub(r"\S", " ", text[start:end])]
        last = end
    pieces.append(text[last:])
    return "".join(pieces)


def js_literal_spans(text):
    """Yield the comment and literal body spans of JavaScript or TypeScript, in order.

    A template's `${` enters code and its matching `}` returns to the template, so a
    substitution holds strings, comments and templates of its own. A slash after a value
    divides, and anywhere else it opens a regular expression when one closes on its line.
    """
    substitutions = []  # the braces open inside each substitution being read
    i = code_from = 0
    divides = False  # whether a slash right after code_from divides
    while True:
        match = JS_TOKEN.search(text, i)
        if not match:
            return
        i, token = match.start(), match.group()
        divides = slash_divides(text[code_from:i], divides)
        if token == "}" and substitutions and not substitutions[-1]:
            substitutions.pop()
            token = "`"
        if token == "`":
            end = TEMPLATE_BODY.match(text, i + 1).end()
            yield i + 1, end
            entered = text.startswith("${", end)
            if entered:
                substitutions.append(0)
            i, divides = end + (2 if entered else 1), not entered
        elif token in ("{", "}"):
            if substitutions:
                substitutions[-1] += 1 if token == "{" else -1
            i, divides = i + 1, token == "}"
        elif token == "/":
            end = None if divides else REGEX_BODY.match(text, i + 1).end()
            if end is not None and text.startswith("/", end):
                yield i + 1, end
                i, divides = end + 1, True
            else:
                i, divides = i + 1, False
        else:
            span, i = comment_or_string(text, i, token, nested=False)
            yield span
            divides = divides if token in ("//", "/*") else True
        code_from = i


def follows_member_access(code, start):
    """Whether the name at start is a member, after `.` or `?.`, or the tail of a `$` name.

    A spread's `...` is no member access.
    """
    end = start
    while end and code[end - 1].isspace():
        end -= 1
    if end == start and code[start - 1:start] == "$":
        return True
    return code[end - 1:end] == "." and code[max(end - 3, 0):end] != "..."


def slash_divides(code, before):
    """Whether a slash after code divides, which it does after a value or a closing tag's `<`.

    It divides after a postfix `++`, `--` or non-null `!` too. Blank code leaves the answer
    as it was before it.
    """
    code = code.rstrip()
    if not code:
        return before
    if code.endswith(("++", "--")):
        return True
    if code.endswith("!") and len(code) > 1 and not code[-2].isspace():
        return slash_divides(code[:-1], before)
    if code[-1].isalnum() or code[-1] in "_$":
        return re.search(r"[\w$]+$", code).group() not in REGEX_KEYWORDS
    return code[-1] in ")]}<"


def jvm_literal_spans(text, kotlin):
    """Yield the comment and literal body spans of Java or Kotlin, in order.

    Kotlin block comments nest and Java ones do not. A Kotlin raw string has no escapes
    and closes at the last quote of a run, a Java text block closes at the first three.
    """
    i = 0
    while True:
        match = JVM_TOKEN.search(text, i)
        if not match:
            return
        i, token = match.start(), match.group()
        if token == '"""':
            end = (RAW_STRING_BODY if kotlin else TEXT_BLOCK_BODY).match(text, i + 3).end()
            while kotlin and text.startswith('""""', end):
                end += 1
            yield i + 3, end
            i = end + 3
        else:
            span, i = comment_or_string(text, i, token, nested=kotlin)
            yield span


def comment_or_string(text, i, token, nested):
    """The span to blank and the index to go on from, for the comment or quote at i.

    A string that reaches the end of its line unclosed ends there.
    """
    if token == "//":
        end = text.find("\n", i)
        end = len(text) if end < 0 else end
        return (i, end), end
    if token == "/*":
        depth = 0
        for mark in COMMENT_MARK.finditer(text, i):
            if mark.group() == "*/":
                depth -= 1
            elif nested or not depth:
                depth += 1
            if not depth:
                return (i, mark.end()), mark.end()
        return (i, len(text)), len(text)
    end = QUOTED_BODY[token].match(text, i + 1).end()
    return (i + 1, end), end + text.startswith(token, end)


def git(repo, *args, data=None):
    result = unpiped.run(["git", "-C", repo, *args], input=data)
    if result.returncode != 0:
        raise GitError("git {} failed: {}".format(
            " ".join(args), result.stderr.decode(errors="replace").strip()))
    return result.stdout


def resolve(repo, ref):
    return git(repo, "rev-parse", "--verify", ref + "^{commit}").decode().strip()


def default_base(repo, head):
    for remote_head in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main",
                        "refs/remotes/origin/master"):
        try:
            return git(repo, "merge-base", head, remote_head).decode().strip()
        except GitError:
            continue
    raise GitError("no origin default branch to take a merge-base with, pass --base")


def is_test_path(path):
    segments = path.split("/")
    for index, segment in enumerate(segments[:-1]):
        lowered = segment.lower()
        if lowered in TEST_SEGMENTS or lowered.endswith("test-support"):
            return True
        if index and segments[index - 1] == "src" and TEST_SOURCE_SET.search(segment):
            return True
    name = segments[-1].lower()
    return ".test." in name or ".spec." in name


def list_tree(repo, rev):
    """Map every path at rev to its blob id."""
    tree = {}
    for line in git(repo, "ls-tree", "-r", "-z", rev).decode(errors="replace").split("\0"):
        if not line:
            continue
        meta, path = line.split("\t", 1)
        mode, kind, sha = meta.split()
        if kind == "blob":
            tree[path] = sha
    return tree


def read_blobs(repo, shas):
    """Read many blobs through one cat-file process."""
    shas = sorted(set(shas))
    if not shas:
        return {}
    out = git(repo, "cat-file", "--batch", data="\n".join(shas).encode() + b"\n")
    blobs, pos = {}, 0
    for sha in shas:
        end = out.index(b"\n", pos)
        header = out[pos:end].split()
        pos = end + 1
        if len(header) < 3 or header[1] == b"missing":
            continue
        size = int(header[2])
        blobs[sha] = out[pos:pos + size].decode("utf-8", errors="replace")
        pos += size + 1
    return blobs


def segments_match(pattern, segments):
    """Match glob segments against a path prefix. Return the matched length or None."""
    def walk(p, s):
        if p == len(pattern):
            return s
        if pattern[p] == "**":
            for skip in range(s, len(segments) + 1):
                found = walk(p + 1, skip)
                if found is not None:
                    return found
            return None
        if s < len(segments) and fnmatch.fnmatchcase(segments[s], pattern[p]):
            return walk(p + 1, s + 1)
        return None
    return walk(0, 0)


class Boundaries:
    def __init__(self, globs):
        self.globs = globs
        self.patterns = [glob.strip("/").split("/") for glob in globs]

    def directory_of(self, path):
        """The boundary directory holding path, or None. Two matches are an error."""
        segments = path.split("/")
        found = []
        for glob, pattern in zip(self.globs, self.patterns):
            matched = segments_match(pattern, segments)
            if matched is not None and matched < len(segments):
                found.append((glob, "/".join(segments[:matched])))
        if len(found) > 1:
            raise GitError("{} matches more than one boundary glob in a run: {}".format(
                path, ", ".join(glob for glob, _ in found)))
        return found[0][1] if found else None

    def directory_of_module(self, path):
        """Like directory_of, for a resolved import path that may name a directory."""
        return self.directory_of(path + "/_")


def node_id(directory):
    """Merge one package spread over several JVM modules into one node."""
    match = JVM_SOURCE_ROOT.search(directory)
    return directory[match.end():] if match else directory


def labels_for(nodes):
    """Short labels: the last two segments, longer only where two would collide."""
    labels = {}
    width = 2
    pending = set(nodes)
    while pending:
        candidates = {node: ".".join(node.split("/")[-width:]) for node in pending}
        counts = Counter(candidates.values())
        for node, label in candidates.items():
            if counts[label] == 1 or width >= len(node.split("/")):
                labels[node] = label if counts[label] == 1 else node
        pending = {node for node in pending if node not in labels}
        width += 1
    return labels


def strip_json_comments(text):
    out, i, in_string = [], 0, False
    while i < len(text):
        char = text[i]
        if in_string:
            out.append(char)
            if char == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            out.append(char)
        elif text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        else:
            out.append(char)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


class Snapshot:
    """The production sources at one revision, parsed once."""

    def __init__(self, repo, rev, cache):
        self.repo, self.rev, self.cache = repo, rev, cache
        self.tree = list_tree(repo, rev)
        self.files = [path for path in self.tree
                      if path.endswith(SOURCE_EXTENSIONS) and not is_test_path(path)]
        tsconfigs = [path for path in self.tree if re.fullmatch(
            r"tsconfig(?:\.[\w-]+)?\.json", posixpath.basename(path))]
        wanted = [self.tree[path] for path in self.files + tsconfigs]
        missing = [sha for sha in wanted if sha not in cache]
        cache.update(read_blobs(repo, missing))
        self.text = {path: cache.get(self.tree[path], "")
                     for path in self.files + tsconfigs}
        self.code = {path: code_view(self.text[path], posixpath.splitext(path)[1])
                     for path in self.files}
        self.tsconfigs = {}
        for path in tsconfigs:
            found = self._paths_of(path) if posixpath.basename(path) == "tsconfig.json" else None
            if found:
                base_url, paths, paths_directory = found
                self.tsconfigs[posixpath.dirname(path)] = (base_url or paths_directory, paths)
        self.packages, self.package_of, self.declared = {}, {}, {}
        for path in self.files:
            if path.endswith(JVM_EXTENSIONS):
                match = PACKAGE.search(self.code[path])
                if match:
                    self.packages.setdefault(match.group(1), set()).add(path)
                    self.package_of[path] = match.group(1)
                self.declared[path] = {posixpath.splitext(posixpath.basename(path))[0]}
                self.declared[path].update(TOP_LEVEL_DECLARATION.findall(self.code[path]))
        self.known = set(self.tree)

    def _paths_of(self, path, seen=()):
        """The baseUrl, the paths and the directory that set them, following relative extends.

        Paths resolve against the baseUrl in force, which a config may inherit while
        declaring its own paths, and otherwise against the directory of the config that
        declared them. An extends path that names no file gets `.json` appended, as tsc
        does.
        """
        try:
            config = json.loads(strip_json_comments(self._config_text(path)))
            options = config.get("compilerOptions", {})
        except (KeyError, ValueError, AttributeError):
            return None
        directory = posixpath.dirname(path)
        inherited = None
        parent = config.get("extends")
        if isinstance(parent, str) and parent.startswith("."):
            parent = posixpath.normpath(posixpath.join(directory, parent))
            if parent not in self.tree and not parent.endswith(".json"):
                parent += ".json"
            if parent not in seen:
                inherited = self._paths_of(parent, seen + (path,))
        base_url, paths, paths_directory = inherited or (None, {}, directory)
        if "baseUrl" in options:
            base_url = posixpath.normpath(posixpath.join(directory, options["baseUrl"]))
        if "paths" in options:
            paths, paths_directory = options["paths"] or {}, directory
        return base_url, paths, paths_directory

    def _config_text(self, path):
        """A config's text, read on first use when it is an extended file no tsconfig*.json."""
        if path not in self.text:
            sha = self.tree[path]
            if sha not in self.cache:
                self.cache.update(read_blobs(self.repo, [sha]))
            self.text[path] = self.cache.get(sha, "")
        return self.text[path]

    def ts_alias(self, path, specifier):
        """Resolve an alias the way TypeScript does: an exact pattern, else the longest prefix."""
        directory = posixpath.dirname(path)
        while True:
            config = self.tsconfigs.get(directory)
            if config:
                base, paths = config
                best = None
                for pattern, targets in paths.items():
                    if not targets:
                        continue
                    prefix, star, suffix = pattern.partition("*")
                    if not star:
                        if specifier == pattern:
                            return self._first_existing(base, targets, "")
                    elif (specifier.startswith(prefix) and specifier.endswith(suffix)
                          and len(specifier) >= len(prefix) + len(suffix)
                          and (best is None or len(prefix) > len(best[0]))):
                        best = (prefix, suffix, targets)
                if best:
                    prefix, suffix, targets = best
                    middle = specifier[len(prefix):len(specifier) - len(suffix)]
                    return self._first_existing(base, targets, middle)
                return None
            if not directory:
                return None
            directory = posixpath.dirname(directory)

    def _resolved(self, target):
        """The file a module path names, trying the extensions and index files TypeScript tries."""
        return next((target + suffix for suffix in TS_RESOLVE_SUFFIXES
                     if target + suffix in self.known), None)

    def _first_existing(self, base, targets, middle):
        """The first of a pattern's targets that names a file, else the first target."""
        candidates = [posixpath.normpath(posixpath.join(base, target.replace("*", middle)))
                      for target in targets]
        return next((candidate for candidate in candidates if self._resolved(candidate)),
                    candidates[0])

    def ts_target(self, path, specifier):
        if specifier.startswith("."):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier))
        else:
            target = self.ts_alias(path, specifier)
        if target is None or target.startswith(".."):
            return None
        return self._resolved(target) or target

    def jvm_targets(self, name, used):
        """The files of the longest known package an import names that declare what it brings in.

        An import naming a declaration brings in that name, and a wildcard brings in each
        name of the package the importer uses, so a package split over two boundaries links
        to the halves declaring them. When no file declares one, every file of the package.
        """
        parts = name.split(".")
        for end in range(len(parts), 0, -1):
            files = self.packages.get(".".join(parts[:end]))
            if files:
                wanted = {parts[end]} if end < len(parts) else used
                return sorted([path for path in files if self.declared[path] & wanted]
                              or files)
        return []

    def graph(self, boundaries):
        nodes, edges = set(), defaultdict(list)
        owner = {}
        for path in self.files:
            directory = boundaries.directory_of(path)
            if directory:
                owner[path] = node_id(directory)
                nodes.add(owner[path])
        unmatched = Counter(posixpath.dirname(path) for path in self.files
                            if path not in owner)
        for path, source in owner.items():
            for number, target_paths in self._imports(path):
                targets = {node_id(directory) for directory in (
                    boundaries.directory_of(target_path)
                    if target_path.endswith(SOURCE_EXTENSIONS)
                    else boundaries.directory_of_module(target_path)
                    for target_path in target_paths) if directory}
                for target in sorted(targets - {source}):
                    edges[(source, target)].append({"file": path, "line": number})
        return nodes, edges, owner, unmatched

    def _imports(self, path):
        """Yield the line and the files of every import in a file, read from its code view.

        A JVM file also depends on the files of its own package declaring a name it uses,
        with no import, at the line of the first such use. A TypeScript specifier can sit
        on a later line than its `import(`, so those are matched over the whole file and
        the specifier is read from the original text at the same offset. A member call such
        as `loader.require(...)` imports nothing.
        """
        code = self.code[path]
        if path.endswith(JVM_EXTENSIONS):
            lines = list(enumerate(code.splitlines(), 1))
            imports = [(number, match) for number, match in
                       ((number, JVM_IMPORT.match(line)) for number, line in lines) if match]
            header = {number for number, _ in imports}
            body = [(number, line) for number, line in lines
                    if number not in header and not PACKAGE.match(line)]
            used = {name for _, line in body for name in IDENTIFIER.findall(line)}
            for number, match in imports:
                targets = self.jvm_targets(match.group(1), used)
                if targets:
                    yield number, targets
            # An import, or a declaration of its own, shadows a name of the package
            local = used - self.declared[path] - {
                IDENTIFIER.findall(match.group())[-1] for _, match in imports}
            siblings = [other for other in self.packages.get(self.package_of.get(path), ())
                        if other != path and self.declared[other] & local]
            if siblings:
                names = local & set().union(*(self.declared[other] for other in siblings))
                yield next(number for number, line in body
                           if names.intersection(IDENTIFIER.findall(line))), sorted(siblings)
            return
        for match in TS_IMPORT.finditer(code):
            if follows_member_access(code, match.start()):
                continue
            start = match.start(2)
            target = self.ts_target(path, self.text[path][start:start + len(match.group(2))])
            if target:
                yield code.count("\n", 0, match.start()) + 1, [target]


def components(nodes, edges):
    """Tarjan's strongly connected components, iterative. Map node to component."""
    adjacency = defaultdict(list)
    for source, target in edges:
        adjacency[source].append(target)
    index, low, on_stack, stack, component = {}, {}, set(), [], {}
    counter = 0
    for root in sorted(nodes):
        if root in index:
            continue
        work = [(root, iter(adjacency[root]))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(adjacency[child])))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component[member] = node
                    if member == node:
                        break
    return component


def shortest_path(edges, start, goal):
    adjacency = defaultdict(list)
    for source, target in edges:
        adjacency[source].append(target)
    previous, queue = {start: None}, deque([start])
    while queue:
        node = queue.popleft()
        if node == goal:
            path = []
            while node is not None:
                path.append(node)
                node = previous[node]
            return path[::-1]
        for child in sorted(adjacency[node]):
            if child not in previous:
                previous[child] = node
                queue.append(child)
    return None


def classify(base_nodes, base_edges, head_nodes, head_edges):
    base_component = components(base_nodes, base_edges)
    head_component = components(head_nodes, head_edges)
    results, counts = [], Counter()
    for (source, target), imports in sorted(head_edges.items()):
        if (source, target) in base_edges:
            continue
        shared_at_base = source in base_component and target in base_component \
            and base_component[source] == base_component[target]
        shared_at_head = head_component[source] == head_component[target]
        if not shared_at_head:
            counts["acyclic"] += 1
            continue
        if not shared_at_base:
            kind = "new_cycle"
        elif (target, source) in head_edges:
            kind = "new_mutual"
        else:
            kind = "deepens"
        counts[kind] += 1
        back = shortest_path(head_edges, target, source)
        cycle = [source] + back
        results.append({
            "from": source, "to": target, "class": kind, "imports": imports,
            "shortest_cycle": [
                {"from": a, "to": b, "imports": len(head_edges[(a, b)])}
                for a, b in zip(cycle, cycle[1:])],
        })
    return results, counts


def words(name):
    if "_" in name or name.isupper():
        return {part.lower() for part in name.split("_") if len(part) >= 4}
    return {part.lower() for part in CAMEL_WORD.findall(name) if len(part) >= 4}


def enclosing_types(code):
    """Each brace pair as (start, end, name, body), where name is the innermost type it is
    inside and body says whether the pair is that type's own body.

    A companion object is a body that takes the name of its class, since a reference
    qualifies its members by the class.
    """
    declarations = sorted(
        [(match.end(), match.group(1), match) for match in TYPE_DECLARATION.finditer(code)
         if not re.search(r"\bcompanion\s+$", code[max(match.start() - 40, 0):match.start()])]
        + [(match.end(), None, match) for match in COMPANION.finditer(code)],
        key=lambda declaration: declaration[0])
    spans, stack, pending, index = [], [], None, 0
    for brace in re.finditer(r"[{}]", code):
        position, char = brace.start(), brace.group()
        while index < len(declarations) and declarations[index][0] <= position:
            pending, index = declarations[index], index + 1
        header = code[pending[0]:position] if pending is not None else ""
        # A brace inside the constructor's parentheses, such as a lambda default value, is no body
        in_header = header.count("(") > header.count(")")
        if char == "{":
            name, body = (stack[-1][1] if stack else None), False
            if pending is not None and not in_header:
                previous = None
                while header != previous:
                    previous, header = header, re.sub(r"\([^()]*\)", "", header)
                if not re.search(r"\b(?:fun|val|var|object)\b|=", header):
                    name, body = pending[1] or name, True
            stack.append((position, name, body))
        elif stack:
            start, name, body = stack.pop()
            spans.append((start, position, name, body))
        if not in_header:
            pending = None
    return spans


def declared_constants(path, code):
    """Constants a file declares, with the type a reference qualifies them by.

    A TypeScript constant and a Kotlin top-level one have no qualifying type, since a
    reference finds them by their own name.
    """
    found = {}
    jvm = path.endswith(JVM_EXTENSIONS)
    spans = enclosing_types(code) if jvm else []
    for match in STATIC_CONSTANT.finditer(code):
        holders = [(start, name, body) for start, end, name, body in spans
                   if start < match.start() < end]
        _, name, body = max(holders) if holders else (None, None, True)
        # A function, initializer or lambda body holds locals, which nothing else can name
        if body:
            found[match.group(1)] = name
    for head in ENUM_HEAD.finditer(code):
        body_start = head.end()
        depth, end = 0, body_start
        while end < len(code):
            char = code[end]
            if char in "({":
                depth += 1
            elif char in ")}":
                if depth == 0:
                    break
                depth -= 1
            elif char == ";" and depth == 0:
                break
            end += 1
        body, previous = code[body_start:end], None
        while body != previous:
            previous, body = body, re.sub(r"\([^()]*\)|\{[^{}]*\}", "", body)
        for entry in ENUM_ENTRY.findall(body):
            found[entry] = head.group(1)
    return found


def imports_by_name(code, name):
    """Whether a TypeScript module imports or re-exports name from another module."""
    return re.search(r"\b(?:import|export)\s+(?:type\s+)?(?:[\w$]+\s*,\s*)?"
                     r"\{{[^}}]*\b{}\b[^}}]*\}}\s*from\b".format(re.escape(name)), code) is not None


def vocabulary_candidates(base, head, base_owner, head_owner, head_edges):
    declared_at_base = defaultdict(set)
    for path, node in base_owner.items():
        declared_at_base[node].update(declared_constants(path, base.code[path]))
    terms = defaultdict(set)
    files_with = defaultdict(list)
    for path, node in head_owner.items():
        terms[node].update(words(posixpath.basename(node)))
        for type_name in TYPE_DECLARATION.findall(head.code[path]):
            terms[node].update(words(type_name))
        for identifier in set(IDENTIFIER.findall(head.code[path])):
            files_with[identifier].append(path)
    declared_here = {path: declared_constants(path, head.code[path]) for path in head_owner}
    candidates = []
    for path, node in sorted(head_owner.items()):
        for name, type_name in sorted(declared_here[path].items()):
            if name in declared_at_base[node]:
                continue
            # A reference names the constant, and the type too unless the constant has none
            mentioning = set(files_with[type_name]) if type_name else None
            by_node = defaultdict(list)
            for other_path in files_with[name]:
                other = head_owner[other_path]
                # A file declaring the same name uses its own, unless it is a TypeScript
                # module importing the other one under an alias
                if (other != node and (mentioning is None or other_path in mentioning)
                        and (type_name or name not in declared_here[other_path]
                             or imports_by_name(head.code[other_path], name))):
                    by_node[other].append(other_path)
            for other, referencing in sorted(by_node.items()):
                candidates.append({
                    "name": name, "declared_in": node, "declaring_type": type_name,
                    "file": path, "referenced_from": other,
                    "referencing_files": sorted(referencing),
                    "edge_back": (other, node) in head_edges,
                    "b_terms": sorted(words(name) & (terms[other] - terms[node])),
                })
    candidates.sort(key=lambda c: (not c["b_terms"], not c["edge_back"], c["name"]))
    return candidates


def unmatched_summary(unmatched, limit=25):
    common = unmatched.most_common()
    summary = {directory: count for directory, count in common[:limit]}
    rest = sum(count for _, count in common[limit:])
    if rest:
        summary["(other directories)"] = rest
    return summary


def mermaid(report, confirmed):
    edges, added, dashed = {}, set(), []
    for edge in report["added_edges"]:
        if edge["class"] == "deepens":
            continue
        added.add((edge["from"], edge["to"]))
        for hop in edge["shortest_cycle"]:
            edges[(hop["from"], hop["to"])] = hop["imports"]
    for candidate in report["vocabulary_candidates"]:
        if candidate["name"] not in confirmed:
            continue
        declarer, referencer = candidate["declared_in"], candidate["referenced_from"]
        dashed.append((declarer, referencer, candidate["name"]))
        for hop in candidate.get("path_back", []):
            edges[(hop["from"], hop["to"])] = hop["imports"]
    nodes = sorted({node for pair in list(edges) + [(a, b) for a, b, _ in dashed]
                    for node in pair})
    if not nodes:
        return "%% no cycle to draw\n"
    ids = {node: "n{}".format(i) for i, node in enumerate(nodes)}
    labels = labels_for(nodes)
    touched = {node for pair in added for node in pair} | \
        {node for a, b, _ in dashed for node in (a, b)}
    lines = ["flowchart LR",
             "  classDef added fill:#e6f4ea,stroke:#2e7d32,color:#1b3d1f",
             "  classDef unchanged fill:#f3f0ea,stroke:#8a7a5c,color:#2b2415"]
    for node in nodes:
        lines.append('  {}["{}"]:::{}'.format(ids[node], labels[node],
                                             "added" if node in touched else "unchanged"))
    link = 0
    emphasised = []
    for (source, target), count in sorted(edges.items()):
        lines.append("  {} -->|{}| {}".format(ids[source], count, ids[target]))
        if (source, target) in added:
            emphasised.append(link)
        link += 1
    for declarer, referencer, name in dashed:
        lines.append("  {} -.->|names {}| {}".format(ids[declarer], name, ids[referencer]))
        emphasised.append(link)
        link += 1
    if emphasised:
        lines.append("  linkStyle {} stroke:#2e7d32,stroke-width:3px".format(
            ",".join(str(i) for i in emphasised)))
    return "\n".join(lines) + "\n"


def analyse(repo, base_ref, head_ref, globs):
    head = resolve(repo, head_ref)
    base = resolve(repo, base_ref) if base_ref else default_base(repo, head)
    boundaries = Boundaries(globs)
    cache = {}
    base_snapshot = Snapshot(repo, base, cache)
    head_snapshot = Snapshot(repo, head, cache)
    base_nodes, base_edges, base_owner, _ = base_snapshot.graph(boundaries)
    head_nodes, head_edges, head_owner, unmatched = head_snapshot.graph(boundaries)
    added, counts = classify(base_nodes, base_edges, head_nodes, head_edges)
    candidates = vocabulary_candidates(base_snapshot, head_snapshot, base_owner,
                                       head_owner, head_edges)
    for candidate in candidates:
        if candidate["edge_back"]:
            back = (candidate["referenced_from"], candidate["declared_in"])
            candidate["path_back"] = [
                {"from": back[0], "to": back[1], "imports": len(head_edges[back])}]
    return {
        "base": base, "head": head, "boundaries": globs,
        "nodes": {"base": len(base_nodes), "head": len(head_nodes)},
        "edges": {"base": len(base_edges), "head": len(head_edges)},
        "counts": {kind: counts[kind] for kind in
                   ("new_cycle", "new_mutual", "deepens", "acyclic")},
        "added_edges": added,
        "vocabulary_candidates": candidates,
        "unmatched": unmatched_summary(unmatched),
    }


def source_directories(snapshot):
    """Every directory that holds production source, directly or below."""
    holding = set()
    for path in snapshot.files:
        directory = posixpath.dirname(path)
        while directory and directory not in holding:
            holding.add(directory)
            directory = posixpath.dirname(directory)
    return holding


def glob_for(directory):
    match = JVM_SOURCE_ROOT.search(directory)
    below = directory[match.end():] if match else directory.split("/src/", 1)[-1] \
        if "/src/" in directory else directory
    return "**/{}/*".format(below)


def detect(repo, head_ref):
    head = resolve(repo, head_ref)
    tree = list_tree(repo, head)
    jvm = [path for path in tree if path.endswith(JVM_EXTENSIONS)]
    texts = read_blobs(repo, [tree[path] for path in jvm])
    globs = set()
    for path in jvm:
        text = texts.get(tree[path], "")
        for call in ARCHUNIT_SLICES.finditer(code_view(text, posixpath.splitext(path)[1])):
            package = ARCHUNIT_PACKAGE.match(text, call.end() - 1)
            if package:
                globs.add("**/{}/*".format(package.group(1).replace(".", "/")))
    snapshot = Snapshot(repo, head, {sha: text for sha, text in texts.items()})
    holding = source_directories(snapshot)
    children = defaultdict(set)
    for directory in holding:
        children[posixpath.dirname(directory)].add(directory)
    direct = {posixpath.dirname(path) for path in snapshot.files}
    containers = []
    for directory in sorted(holding):
        name = posixpath.basename(directory)
        if name not in DETECT_DIR_NAMES | SERVICE_DIR_NAMES:
            continue
        if len(children[directory]) < 2:
            continue
        globs.add(glob_for(directory))
        # JVM feature slices keep classes in their own packages, so a JVM feature
        # package with only subpackages groups features. TypeScript features can
        # keep their code in subfolders.
        if name in FEATURE_DIR_NAMES and JVM_SOURCE_ROOT.search(directory + "/"):
            for child in sorted(children[directory]):
                if child not in direct and len(children[child]) >= 2:
                    containers.append({"directory": child, "glob": glob_for(child)})
    runs = group_runs(sorted(globs), holding)
    return {"head": head, "runs": runs, "containers": containers}


def group_runs(globs, holding):
    """Split globs so that no run holds a glob nested inside another's boundary."""
    boundary_dirs = {}
    for glob in globs:
        boundaries = Boundaries([glob])
        boundary_dirs[glob] = {directory for directory in
                               (boundaries.directory_of(path + "/_") for path in holding)
                               if directory}
    depth = {}
    for glob in globs:
        depth[glob] = sum(
            1 for other in globs if other != glob and any(
                inner.startswith(outer + "/")
                for inner in boundary_dirs[glob] for outer in boundary_dirs[other]))
    runs = defaultdict(list)
    for glob in globs:
        if boundary_dirs[glob]:
            runs[depth[glob]].append(glob)
    return [runs[level] for level in sorted(runs)]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("\n\n", 1)[1])
    parser.add_argument("--repo", default=".", help="repository checkout (default .)")
    parser.add_argument("--base", help="base revision (default: merge-base with origin's default branch)")
    parser.add_argument("--head", default="HEAD", help="head revision (default HEAD)")
    parser.add_argument("--boundary", action="append", default=[], metavar="GLOB",
                        help="boundary glob; the last * names the boundary, repeatable")
    parser.add_argument("--format", choices=("json", "mermaid"), default="json")
    parser.add_argument("--confirm", action="append", default=[], metavar="NAME",
                        help="a vocabulary candidate the reviewer confirmed, drawn dashed")
    parser.add_argument("--detect", action="store_true",
                        help="print the boundary runs found at --head and exit")
    args = parser.parse_args(argv)
    try:
        if args.detect:
            print(json.dumps(detect(args.repo, args.head), indent=2))
            return 0
        if not args.boundary:
            parser.error("--boundary is required unless --detect is given")
        report = analyse(args.repo, args.base, args.head, args.boundary)
    except GitError as error:
        print("boundary-cycles: {}".format(error), file=sys.stderr)
        return 2
    known = {candidate["name"] for candidate in report["vocabulary_candidates"]}
    for name in args.confirm:
        if name not in known:
            print("boundary-cycles: --confirm {} names no vocabulary candidate".format(name),
                  file=sys.stderr)
    if args.format == "mermaid":
        sys.stdout.write(mermaid(report, set(args.confirm)))
    else:
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
