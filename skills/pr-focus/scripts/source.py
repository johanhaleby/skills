"""Where the code of a review comes from: a git head commit, or a plain directory for fixtures.

Both answer the same questions, so the rest of the scripts never call git themselves:
which files changed, what a file said at the head, and which files make up the main code."""
import difflib, os, re, subprocess, tempfile

import lang

def git(args, cwd=None):
    return subprocess.run(["git"] + args, capture_output=True, encoding="utf-8", errors="replace", check=True, cwd=cwd).stdout


def blob_url(remote):
    """https://github.com/owner/repo/blob/ from an ssh or https remote."""
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", remote.strip())
    if not m:
        raise SystemExit(f"cannot read a GitHub owner and repo from the remote {remote!r}; pass --repo-url")
    return f"https://github.com/{m.group(1)}/blob/"



def split_lines(text):
    """The file's lines, without the empty one after a final newline."""
    lines = text.split("\n")
    return lines[:-1] if len(lines) > 1 and lines[-1] == "" else lines

class Source:
    head = ""
    repo_url = ""   # blob URL prefix ending in the head, links are repo_url + path

    def __init__(self):
        self._lines = {}

    def text(self, path):
        raise NotImplementedError

    def lines(self, path):
        if path not in self._lines:
            self._lines[path] = split_lines(self.text(path))
        return self._lines[path]

    def exists(self, path):
        try:
            self.text(path)
            return True
        except Exception:
            return False

    def all_files(self):
        raise NotImplementedError

    def changed(self):
        """[(status, path)], status A, M, D or R."""
        raise NotImplementedError

    def main_code_files(self):
        return [f for f in self.all_files() if lang.is_code(f) and not lang.is_test(f)]

    def commit_message(self, sha):
        raise NotImplementedError

    def diff_text(self):
        raise NotImplementedError

    def base_source(self):
        """The same repository at the merge base, as a source, or None when the change has no earlier state."""
        return None

    def base_files(self):
        base = self.base_source()
        return base.all_files() if base else []

    def base_text(self, path):
        base = self.base_source()
        if not base:
            raise KeyError(path)
        return base.text(path)

    def preload(self, paths):
        """Read many files at once. A no-op for sources that read cheaply."""


class GitSource(Source):
    def __init__(self, head, base, remote_url=None, cwd=None):
        super().__init__()
        self.cwd = cwd
        self.head = git(["rev-parse", head], cwd).strip()
        self.base = base
        if remote_url:
            blob = remote_url.rstrip("/").removesuffix(".git") + "/blob/"
        else:
            try:
                remote = git(["remote", "get-url", "origin"], cwd)
            except subprocess.CalledProcessError:
                raise SystemExit("the repository has no remote named origin; pass --repo-url with the repository's web address")
            blob = blob_url(remote)
        self.repo_url = blob + self.head + "/"
        self.remote_url = remote_url
        self._all = None
        self._base_source = None

    def base_source(self):
        if self._base_source is None:
            merge_base = git(["merge-base", self.base, self.head], self.cwd).strip()
            self._base_source = GitSource(merge_base, merge_base, remote_url=self.repo_url.split("/blob/")[0], cwd=self.cwd)
        return self._base_source

    def text(self, path):
        return git(["show", f"{self.head}:{path}"], self.cwd)

    def preload(self, paths):
        todo = [p for p in paths if p not in self._lines]
        if not todo:
            return
        # Files, not pipes: a pipe in both directions can stall once the answers outgrow the pipe buffer
        with tempfile.TemporaryFile() as inp, tempfile.TemporaryFile() as outf:
            inp.write("".join(f"{self.head}:{p}\n" for p in todo).encode())
            inp.seek(0)
            subprocess.run(["git", "cat-file", "--batch"], stdin=inp, stdout=outf, check=True, cwd=self.cwd)
            outf.seek(0)
            out = outf.read()
        pos = 0
        for p in todo:
            end = out.index(b"\n", pos)
            header = out[pos:end].decode().split()
            pos = end + 1
            if header[-1] == "missing":
                continue
            size = int(header[2])
            self._lines[p] = split_lines(out[pos:pos + size].decode("utf-8", "replace"))
            pos += size + 1

    def all_files(self):
        if self._all is None:
            self._all = git(["ls-tree", "-r", "--name-only", self.head], self.cwd).split("\n")
            self._all = [f for f in self._all if f]
        return self._all

    def changed(self):
        out = git(["diff", "--name-status", "-M", f"{self.base}...{self.head}"], self.cwd)
        rows = []
        for line in out.splitlines():
            parts = line.split("\t")
            rows.append((parts[0][0], parts[-1]))
        return rows

    def commit_message(self, sha):
        return git(["show", "-s", "--format=%B", sha], self.cwd)

    def commits(self):
        out = git(["log", "--format=%H%x09%s", f"{self.base}..{self.head}"], self.cwd)
        return [tuple(l.split("\t", 1)) for l in out.splitlines()]

    def commit_messages(self):
        """[(sha, message)] of the change's commits, newest first, in one git call."""
        out = git(["log", "--format=%H%x1f%B%x1e", f"{self.base}..{self.head}"], self.cwd)
        return [tuple(r.strip("\n").split("\x1f", 1)) for r in out.split("\x1e") if r.strip()]

    def changed_lines(self):
        """{path: set of line numbers at the head that the change adds or alters}."""
        out = git(["diff", "-U0", "-M", f"{self.base}...{self.head}"], self.cwd)
        lines, path = {}, None
        for line in out.splitlines():
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else None
                if path:
                    lines.setdefault(path, set())
            elif line.startswith("@@") and path:
                m = re.search(r"\+(\d+)(?:,(\d+))?", line)
                start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
                lines[path].update(range(start, start + count))
        return lines

    def diff_text(self):
        """The change as a unified diff without context lines, from the merge base to the head."""
        return git(["-c", "core.quotepath=false", "diff", "--no-color", "--no-ext-diff", "-U0", "-M", f"{self.base}...{self.head}"], self.cwd)

    def changed_between(self, earlier):
        """Paths whose content differs between an earlier head and this one."""
        return set(git(["diff", "--name-only", earlier, self.head], self.cwd).split())


class DirSource(Source):
    """A directory treated as one change that adds every file in it. Used by the fixtures."""

    def __init__(self, root, repo_url="https://example.invalid/repo/blob/head/"):
        super().__init__()
        self.root = os.path.abspath(root)
        self.head = "fixture"
        self.base = None
        self.repo_url = repo_url
        self._all = sorted(os.path.relpath(os.path.join(d, f), self.root)
                           for d, _, fs in os.walk(self.root) for f in fs
                           if f not in ("expected.json", "content.json"))

    def text(self, path):
        with open(os.path.join(self.root, path), encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def all_files(self):
        return self._all

    def changed(self):
        return [("A", f) for f in self._all]

    def commit_message(self, sha):
        raise KeyError(sha)

    def commits(self):
        return []

    def commit_messages(self):
        return []

    def changed_lines(self):
        """Every line of an added file is changed, so no file needs a line list."""
        return None

    def diff_text(self):
        """No diff: every file of a fixture is new."""
        return None

    def changed_between(self, earlier):
        return set()


class DirPairSource(DirSource):
    """Two directories, the state before a change and after it. Used by the stored-data fixtures."""

    def __init__(self, before, after, repo_url="https://example.invalid/repo/blob/head/"):
        super().__init__(after, repo_url)
        self.before = DirSource(before, repo_url.replace("/blob/head/", "/blob/base/"))
        self.base = "before"

    def base_source(self):
        return self.before

    def _differing(self):
        """[(status, path)] of the files that are not the same on both sides."""
        old, new = set(self.before.all_files()), set(self.all_files())
        rows = [("A", p) for p in new - old] + [("D", p) for p in old - new]
        rows += [("M", p) for p in old & new if self.before.text(p) != self.text(p)]
        return sorted(rows, key=lambda r: r[1])

    def changed(self):
        return self._differing()

    def diff_text(self):
        out = []
        for status, path in self._differing():
            if status == "D":
                continue
            old = [] if status == "A" else self.before.lines(path)
            diff = list(difflib.unified_diff(old, self.lines(path), "/dev/null" if status == "A" else f"a/{path}",
                                             f"b/{path}", n=0, lineterm=""))
            out += [f"diff --git a/{path} b/{path}"] + diff
        return "\n".join(out)

    def changed_lines(self):
        return {path: set(range(a, b + 1)) for path, f in self._hunks().items() for a, b in f}

    def _hunks(self):
        out = {}
        for status, path in self._differing():
            if status == "D":
                continue
            old = [] if status == "A" else self.before.lines(path)
            ops = difflib.SequenceMatcher(None, old, self.lines(path), autojunk=False).get_opcodes()
            out[path] = [(j1 + 1, j2) for tag, _, _, j1, j2 in ops if tag in ("replace", "insert")]
        return out

