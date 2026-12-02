#!/usr/bin/env python3
"""Run an event-model script with a Python interpreter that has PyYAML.

Usage:
  run_with_yaml.py <script> [arguments...]

Set EVENT_MODEL_PYTHON to prefer a specific Python executable. The launcher verifies that
the interpreter can import yaml before it runs the script.

When the chosen interpreter is the one already running the launcher, and it was started with
no interpreter options, the script runs in this process instead of a new one. Starting a
second interpreter takes longer than most script runs do, and a new process started
the same way with the same environment would behave the same. The one difference is a few
extra stack frames, which only matters for YAML nested close to the recursion limit.
"""
import os
import runpy
import shutil
import subprocess
import sys

# `python -c` puts the working directory first on sys.path, so drop it or a yaml/ there
# passes as PyYAML
PROBE = "import sys\nif sys.path[:1] == ['']:\n    del sys.path[0]\nimport yaml"


def candidates():
    requested = os.environ.get("EVENT_MODEL_PYTHON")
    raw = [requested, sys.executable, shutil.which("python3"),
           "/usr/local/bin/python3", "/opt/homebrew/bin/python3"]
    seen = set()
    for value in raw:
        if not value:
            continue
        path = shutil.which(value) if os.path.sep not in value else value
        if not path or not os.path.isfile(path):
            continue
        resolved = os.path.realpath(path)
        if resolved in seen:
            continue
        seen.add(resolved)
        yield path


def has_yaml(python):
    try:
        result = subprocess.run(
            [python, "-c", PROBE],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False
    return result.returncode == 0


def runs_here(python):
    """Whether python is this interpreter, started with no options before the launcher's path
    and with the launcher's directory first on sys.path, which PYTHONSAFEPATH turns off."""
    if (os.path.abspath(python) != os.path.abspath(sys.executable)
            or getattr(sys, "orig_argv", [])[1:2] != sys.argv[:1]
            or getattr(sys.flags, "safe_path", False)):
        return False
    # Without the launcher's directory, like PROBE, or a yaml/ beside the launcher passes as PyYAML
    launcher_dir = sys.path.pop(0)
    try:
        import yaml  # noqa: F401
    except Exception:
        return False
    finally:
        sys.path.insert(0, launcher_dir)
    return True


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    script = os.path.realpath(sys.argv[1])
    if not os.path.isfile(script) or not os.access(script, os.R_OK):
        print(f"UNSUPPORTED: cannot read event-model script {sys.argv[1]}")
        return 2
    for python in candidates():
        if runs_here(python):
            sys.argv = [script, *sys.argv[2:]]
            sys.path[0] = os.path.dirname(script)
            runpy.run_path(script, run_name="__main__")
            return 0
        if has_yaml(python):
            os.execv(python, [python, script, *sys.argv[2:]])
    print("UNSUPPORTED: no Python interpreter with PyYAML is available. "
          "Set EVENT_MODEL_PYTHON to one that can import yaml.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
