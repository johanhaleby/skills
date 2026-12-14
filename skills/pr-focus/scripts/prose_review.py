"""The check on the prose reader's result: DIR/prose-review.json must exist, name the sha256 of the DIR/prose.md it read, and list
what is left to fix. The reader itself is the `prose` entry of dispatch.py."""
import hashlib
import json
import os

REVIEW = "prose-review.json"
PROSE = "prose.md"


def sha256_of(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def check(out, require=False):
    """(status, lines): status is "ok" (nothing left), "open" (the reader still returns lines, each to fix or decide out loud) or
    "refused" (a missing or stale review). Without `require`, a missing review is "ok", since no reader was asked for."""
    review = os.path.join(out, REVIEW)
    prose = os.path.join(out, PROSE)
    if not os.path.exists(prose):
        return "refused", ["%s is missing, run build first" % prose]
    if not os.path.exists(review):
        if require:
            return "refused", ["%s is missing, dispatch the prose reader (dispatch --prose) and rerun" % review]
        return "ok", ["no prose review asked for"]
    try:
        with open(review, encoding="utf-8") as fh:
            data = json.load(fh)
        recorded, changes = data["sha256"], data["changes"]
        if not isinstance(changes, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return "refused", ["%s must hold {\"sha256\": ..., \"changes\": [...]}" % review]
    if recorded != sha256_of(prose):
        return "refused", ["%s was read from an older %s (sha256 differs), dispatch the prose reader again" % (REVIEW, PROSE)]
    if changes:
        return "open", ["line %s: %s -> %s" % (c.get("line", "?"), c.get("text", ""), c.get("rewrite", "")) if isinstance(c, dict) else str(c)
                        for c in changes]
    return "ok", ["the prose reader returned nothing"]
