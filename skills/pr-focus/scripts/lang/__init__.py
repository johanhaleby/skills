"""The language adapters, one module per family, and the questions about a file that the other scripts ask.

An adapter answers: EXTENSIONS, LANGS and is_test. Its layout: PACKAGE_LAYERS and rel_dir, and split_module where
the layers come from packages. Its parsing and edges:
strip_code, declared_names, package_of, supertypes, is_interface and edges. Its excerpts: block, is_declaration and
declarations_after_first. Its doc comments: declarations, doc_comment, comment_at and words. Its callers: fun, val,
lam, body_end, entry_of, opens_on_function and the small tests of a line the caller scan needs."""
import re

from . import generic, jvm, python, typescript

ADAPTERS = (jvm, python, typescript, generic)
# Config by name, whatever the extension says
BUILD_FILES = {"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "pom.xml", "gradlew", "mvnw", "Makefile", "package.json", "Package.swift"}
TEST_DIR = re.compile(r"(^|/)(src/)?(test|tests|testFixtures|integrationTest|itest|it|androidTest)/")
HIGHLIGHT = {"kotlin", "java", "python", "typescript", "javascript", "bash", "clojure", "fsharp", "go", "rust", "ruby", "swift", "markdown", "yaml", "xml", "sql", "json", "properties"}   # what the page can load a grammar for
LANG_BY_EXTENSION = (((".kt", ".kts"), "kotlin"), ((".java",), "java"), ((".py",), "python"), ((".ts", ".tsx", ".mts", ".cts"), "typescript"),
                     ((".js", ".jsx", ".mjs", ".cjs"), "javascript"), *(((e,), name) for e, name in generic.NAMES.items()), ((".md",), "markdown"), ((".yaml", ".yml"), "yaml"),
                     ((".json",), "json"), ((".sql",), "sql"), ((".xml", ".html"), "xml"),
                     ((".properties", ".toml", ".gradle"), "properties"))


def adapter(path):
    """The adapter of a code file, or None."""
    if path.rpartition("/")[2] in BUILD_FILES:
        return None
    return next((a for a in ADAPTERS if path.endswith(a.EXTENSIONS)), None)


def adapter_of_lang(name):
    return next((a for a in ADAPTERS if name in a.LANGS), None)


def syntax(path):
    """The adapter that cuts excerpts of a file. A file no adapter owns is cut by braces and indentation, as the JVM's are."""
    return adapter(path) or jvm


def lang(path):
    """The highlight name of any file."""
    return next((name for extensions, name in LANG_BY_EXTENSION if path.endswith(extensions)), "plaintext")


def script_language(path, lines):
    """The language a `#!` line gives a file whose name says nothing, or None."""
    name = path.rpartition("/")[2]
    if "." in name or name in BUILD_FILES or not lines:
        return None
    return generic.script_language(lines[0])


def is_code(path):
    return adapter(path) is not None


def is_test(path):
    return bool(TEST_DIR.search(path)) or any(a.is_test(path) for a in ADAPTERS)
