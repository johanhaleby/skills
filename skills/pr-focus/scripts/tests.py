"""The test candidates of a change, found with no model: tests that mock heavily, tests of an endpoint that are not API tests, tests that
roll back transactional code, and changed code that no test names. A subagent reads only these, against the repository's own test guidance.

Everything is read from git objects at head and never from the working tree. A match is by name, so a candidate is a place to look and no verdict."""
import os
import re
import subprocess

import lang
from facts import changed_lines

MOCKS = 4   # a test file with this many mock declarations is a candidate
UNTESTED_LINES = 5   # changed code no test names is a candidate from this many changed lines, below that it is a rename or a constant
# Not classes, so a name match on them says nothing
NOT_CLASSES = {"__init__", "index", "main", "conftest"}
API = re.compile(r"io\.restassured|RestAssured|MockMvc|WebTestClient|TestRestTemplate|supertest")
API_NAME = re.compile(r"(RestTest|ApiTest|WebTest)$")
INTEGRATION = re.compile(r"@SpringBootTest|@DataMongoTest|@DataJpaTest|@Testcontainers|@Container\b")
INTEGRATION_NAME = re.compile(r"(IT|ITest|IntegrationTest|TransactionTest)$|ITestSupport|IntegrationTestSupport")
SUPERTYPE = re.compile(r"\bextends\s+(\w+)|\bclass\s+\w+\s*:\s*(\w+)|\)\s*:\s*(\w+)\s*\(")
MOCK = re.compile(r"@(?:Mock|MockBean|MockitoBean|MockkBean|MockitoSpyBean|SpyBean|Spy)\b|\bmockk?[(<]|\bspyk\(|\bMagicMock\(|"
                  r"\bjest\.(?:fn|mock)\(|\bvi\.(?:fn|mock)\(|\bsinon\.stub\(")
PY_MOCK = re.compile(r"(?<![\w.])patch\(")
TRANSACTIONAL_TEST = re.compile(r"@Transactional\b")
# Written to read the same as an ERE for `git grep`, which finds the unchanged tests that control a boundary
BOUNDARY = r"TransactionTemplate|transactionTemplate|TestTransaction|PlatformTransactionManager|TransactionalOperator|@Commit([^A-Za-z]|$)|@Rollback\( *false|ExplicitTransactionService|withTransaction"
BOUNDARY_RE = re.compile(BOUNDARY)
ENDPOINT = re.compile(r"@RestController|@Controller\b|@(?:Get|Post|Put|Delete|Patch|Request)Mapping|@Path\(|@app\.(?:get|post|put|delete|route)|router\.(?:get|post|put|delete)\(")
MARKER = re.compile(r"@Transactional\b|TransactionTemplate|transactionTemplate|TransactionalOperator|withTransaction|inTransaction|startTransaction|"
                    r"Propagation\.REQUIRES_NEW|@RetryOnOptimisticLocking|TransactionSynchronization|afterCommit|@TransactionalEventListener|@Lock\(|PESSIMISTIC_|FOR UPDATE")
GUIDANCE_FILES = ("AGENTS.md", "CLAUDE.md")
HEADING = re.compile(r"^#{1,6}\s+(.*\S)")


class GitError(Exception):
    pass


def git(repo, args, data=None, ok=(0,)):
    """Stdout of a git command as bytes. An exit code in `ok` is no error, which is how `git grep` says it found nothing."""
    done = subprocess.run(["git"] + args, capture_output=True, cwd=repo, input=data)
    if done.returncode not in ok:
        last = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:]
        raise GitError(last[0] if last else f"exit {done.returncode}")
    return done.stdout


def stem(path):
    return os.path.basename(path).rsplit(".", 1)[0]


def supertypes(text):
    return [n for m in SUPERTYPE.finditer(text) for n in m.groups() if n]


def level_of(path, text):
    """api, integration or unit, api first. The class name and the classes it extends are matched by name, with no resolution."""
    names = [stem(path)] + supertypes(text)
    if API.search(text) or any(API_NAME.search(n) for n in names):
        return "api"
    if INTEGRATION.search(text) or any(INTEGRATION_NAME.search(n) for n in names):
        return "integration"
    return "unit"


def mocks_in(path, text):
    return len(MOCK.findall(text)) + (len(PY_MOCK.findall(text)) if path.endswith(".py") else 0)


def has_boundary_control(path, text):
    return bool(BOUNDARY_RE.search(text)) or "TransactionTest" in " ".join([stem(path)] + supertypes(text))


def test_file(path, text, code_stems):
    words = {w for w in set(code_stems.values()) if re.search(rf"(?<![A-Za-z0-9_]){re.escape(w)}(?![A-Za-z0-9_])", text)}
    return dict(path=path, level=level_of(path, text), mocks=mocks_in(path, text), transactional_test=bool(TRANSACTIONAL_TEST.search(text)),
                boundary_control=has_boundary_control(path, text), subjects=sorted(p for p, s in code_stems.items() if s in words))


def is_candidate(report, endpoints):
    """Whether a changed test file mocks heavily, tests an endpoint below the API level, or rolls its transactions back."""
    return (report["mocks"] >= MOCKS or report["transactional_test"]
            or (report["level"] != "api" and any(s in endpoints for s in report["subjects"])))


def marked_lines(text, marks):
    """The head lines with a transaction marker that the change adds or alters, all lines for a file it adds."""
    lines = text.split("\n")
    if marks.get("new"):
        wanted = range(1, len(lines) + 1)
    else:
        wanted = [n for a, b in marks.get("added", []) for n in range(a, b + 1)]
    return [n for n in wanted if n <= len(lines) and MARKER.search(lines[n - 1])]


def naming_tests(repo, head, names):
    """{name: sorted test paths at head that hold the name as a whole word}, from one `git grep`."""
    found = {}
    if not names:
        return found
    out = git(repo, ["grep", "-F", "-w", "-o", "-I", "-f", "-", head], "\n".join(sorted(names)).encode() + b"\n", ok=(0, 1))
    prefix = head + ":"
    for line in out.decode("utf-8", "replace").splitlines():
        path, _, name = line.removeprefix(prefix).rpartition(":")
        if lang.is_test(path):
            found.setdefault(name, set()).add(path)
    return {n: sorted(p) for n, p in found.items()}


def controlling_tests(repo, head):
    """The paths at head whose text matches BOUNDARY."""
    out = git(repo, ["grep", "-l", "-I", "-E", BOUNDARY, head], ok=(0, 1))
    return {line.removeprefix(head + ":") for line in out.decode("utf-8", "replace").splitlines()}


def conventions(src, changed):
    """Headings that mention tests in the AGENTS.md and CLAUDE.md of the repository root and of every directory above a changed file."""
    dirs = {""}
    for p in changed:
        d = os.path.dirname(p)
        while d:
            dirs.add(d)
            d = os.path.dirname(d)
    present = set(src.all_files())
    guides = sorted(p for p in (os.path.join(d, n) for d in dirs for n in GUIDANCE_FILES) if p in present)
    return [dict(path=p, line=i, heading=m.group(1)) for p in guides for i, t in enumerate(src.lines(p), 1)
            if (m := HEADING.match(t)) and "test" in m.group(1).lower()]


def compute(src, files, locks):
    """The `tests` fact. `src` is the GitSource of the change, `files` is facts["files"] and `locks` is facts["locks"], whose hit files count
    as transactional."""
    empty = dict(files=[], endpoints=[], transactional=[], untested=[], conventions=[], candidates=0)
    try:
        return analyse(src, files, locks)
    except (GitError, subprocess.CalledProcessError) as e:
        return dict(empty, error=str(e))


def analyse(src, files, locks):
    live = [f for f in files if f["status"] != "D"]
    code = {f["path"]: f for f in live if f["kind"] == "code" and not f.get("test")}
    tests = [f["path"] for f in live if (f["kind"] == "test" or f.get("test")) and lang.is_code(f["path"])]
    src.preload(list(code) + tests)
    texts = {p: "\n".join(src.lines(p)) for p in list(code) + tests}
    code_stems = {p: stem(p) for p in code}
    reports = [test_file(p, texts[p], code_stems) for p in tests]
    endpoints = sorted(p for p in code if ENDPOINT.search(texts[p]))
    hits = (locks or {}).get("hits", [])
    lock_paths = {h["path"] for h in hits}
    transactional = []
    for p in sorted(code):
        lines = sorted(set(marked_lines(texts[p], code[p]["marks"])) | {h["line"] for h in hits if h["path"] == p})
        if lines or p in lock_paths:
            transactional.append(dict(path=p, lines=lines))
    named = naming_tests(src.cwd, src.head, {s for s in code_stems.values() if s not in NOT_CLASSES})
    for t in transactional:
        t["tests"] = named.get(code_stems[t["path"]], [])
    untested = sorted(p for p, s in code_stems.items() if s not in NOT_CLASSES and not named.get(s) and changed_lines(code[p]) >= UNTESTED_LINES)
    controlled = {r["path"] for r in reports if r["boundary_control"]}
    if transactional:
        controlled |= controlling_tests(src.cwd, src.head)
    uncontrolled = [t for t in transactional if not any(p in controlled or "TransactionTest" in stem(p) for p in t["tests"])]
    # A test file that matches two rules is one candidate to read
    candidates = sum(is_candidate(r, endpoints) for r in reports) + len(uncontrolled) + len(untested)
    return dict(files=reports, endpoints=endpoints, transactional=transactional, untested=untested,
                conventions=conventions(src, [f["path"] for f in live]), candidates=candidates)
