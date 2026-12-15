"""The oversight scores a pull request's author wrote in its body, read with oversight's own parser. The levels come from
`parse_marker`, which `gate` reads the block with. The reasons are the text after each level in the block's two lines, which `format_block` writes."""
import importlib.util
import os
import re
import sys

import deps

OVERSIGHT = "oversight/scripts/oversight.py"
LINES = {"risk": "If it is wrong", "understanding": "New to understand"}


def load():
    """The oversight module, or None where the skill is not installed beside this one."""
    path = deps.find(OVERSIGHT, vendored=False)
    if not path:
        return None
    folder = os.path.dirname(path)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    spec = importlib.util.spec_from_file_location("oversight", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compute(body):
    """`{"risk": {"level", "reason"}, "understanding": {...}}` for a body with a readable block, else None. A body without a block,
    a block this oversight cannot read, or no oversight at all gives no scores, and the page shows no badge."""
    oversight = load()
    if oversight is None or not body:
        return None
    try:
        marker = oversight.parse_marker(body)
    except oversight.Refusal:
        return None
    if not marker.get("marked"):
        return None
    block = body[body.rfind(oversight.BLOCK_HEADING, 0, oversight.MARKER.search(body).start()):]
    return {key: dict(level=marker[key], reason=reason_of(block, label, marker[key])) for key, label in LINES.items()}


def reason_of(block, label, level):
    """The sentence after `- <label>: <level>.`, empty when the block has none."""
    found = re.search(rf"^- {label}: {level}\.[ \t]*(.*?)[ \t\r]*$", block, re.MULTILINE)
    return found.group(1) if found else ""
