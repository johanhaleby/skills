"""The fallback for source files no other adapter reads. Each changed file gets a box in its directory's band. There are
no arrows, declarations or callers, and the page says so."""
import re

from . import jvm
from .jvm import declarations_after_first, is_declaration

LINE_COMMENT = re.compile(r"^\s*(#|;).*$")
ESCAPE = re.compile(r"\\.")
# A lifetime stands where a type does, so a shell string such as 'it failed' is left alone
LIFETIME = re.compile(r"(?:(?<=[<&])|(?<=[,:+] ))'[a-z_]\w*(?![\w'])(?=[,>)]|\s*[{+\w\[(&]|\s*$)"
                      r"|^\s*'[a-z_]\w*(?=:)|(?:(?<=\bbreak )|(?<=\bcontinue ))'[a-z_]\w*(?![\w'])")
RUBY_OPENER = re.compile(r"^\s*(def|class|module)\s")
# A definition that ends on its own line, as `def a; 1; end` or `def full = "x"`
RUBY_ONE_LINE = re.compile(r";\s*end\s*$|^\s*def\s+[^\s(]+(?:\((?:[^()]|\([^()]*\))*\))?\s+=\s")

NAMES = {".sh": "bash", ".bash": "bash", ".zsh": "bash", ".clj": "clojure", ".fs": "fsharp", ".go": "go", ".rs": "rust", ".rb": "ruby", ".swift": "swift"}
SPOKEN = {"bash": "shell", "clojure": "Clojure", "fsharp": "F#", "go": "Go", "rust": "Rust", "ruby": "Ruby", "swift": "Swift"}
EXTENSIONS = tuple(NAMES)
LANGS = tuple(NAMES.values())
SHELL = (".sh", ".bash", ".zsh")
PACKAGE_LAYERS = False
CALLERS = False
TEST_NAME = re.compile(r"(_test\.go|_spec\.rb|Tests\.swift|\.bats)$|(^|/)spec/[^/]*\.rb$|(^|/)Tests/.*\.swift$")


SHEBANG = re.compile(r"^#!.*\b(?:(?P<bash>bash|sh|zsh|ksh)|(?P<ruby>ruby))\b")


def script_language(first_line):
    """The language a `#!` line names, for a file whose name says nothing, or None."""
    m = SHEBANG.match(first_line)
    return m and m.lastgroup


def is_test(path):
    return bool(TEST_NAME.search(path))


def rel_dir(directory):
    return directory


def edges(src, files):
    return dict(declares={f: set() for f in files}, package={f: "" for f in files}, supertypes={f: {} for f in files},
                interfaces={f: set() for f in files}, uses={}, injected=lambda a, b: False, unresolved=[], unparsed=[])


def block(lines, start):
    """As the JVM's, after blanking what reads as a brace or a quote and is none: whole line comments of shell, Ruby and
    Clojure, backslash escapes and Rust lifetimes. A Ruby definition ends at the `end` of its indentation, and a shell
    brace on a line of its own belongs to the line above it."""
    if RUBY_OPENER.match(lines[start - 1]) and not RUBY_ONE_LINE.search(re.sub(r"\s#(?!\{).*", "", lines[start - 1])):
        depth = jvm.indent(lines[start - 1])
        end = next((i for i in range(start + 1, len(lines) + 1)
                    if lines[i - 1].strip() == "end" and jvm.indent(lines[i - 1]) == depth), None)
        if end:
            return jvm.block(lines[:start], start)[0], end
    code = [LIFETIME.sub("", ESCAPE.sub("", LINE_COMMENT.sub("", t))) for t in lines]
    if start < len(code) and code[start].strip() == "{":
        code[start - 1], code[start] = code[start - 1] + " {", ""
    return jvm.block(code, start)


def declarations(lines):
    return []


def opens_on_function(text):
    return False


def words(line):
    return " ".join(line.strip().lstrip("#/;").split())
