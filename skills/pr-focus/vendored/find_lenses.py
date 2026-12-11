#!/usr/bin/env python3
"""Find the PR Lens diagrams a repository already has.

The companion to find_stories.py, and it exists for the same reason: discovery is
mechanical, so it belongs in a script rather than in prose a reviewer has to
remember to follow. Judging which diagram matters is not mechanical, so this
prints every one with its views and the commit it was drawn against, and leaves
that call to the reader.

An SVG beside a JSON manifest was invisible to every search a repository had.
A reviewer can rule that no committed picture covers a change and draw a new
domain story, while a data-flow lens on that exact path sits in a documentation
folder nobody searched.


    python3 find_lenses.py [repo-root] [--json]

A lens is a manifest.json whose kind is render-manifest. Diagrams are found
anywhere in the tree, for the reason find_stories.py gives: the documentation
directory is not a fixed name or depth.

Standard library only.
"""

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

MANIFEST = "manifest.json"
MANIFEST_KIND = "render-manifest"
GRAPH = "drawn.graph.json"
GRAPH_KIND = "graph"
# The deltas the contract defines. Anything else, including absent, is unknown
# rather than unchanged: a node carrying no delta says nothing about whether the
# change touched it, and treating that as unchanged is what reports a pull
# request copy as documentation.
DELTAS = ("added", "modified", "removed", "unchanged")

# Same exclusions as find_stories.py. Build output, dependencies and an agent's
# own scratch space are not the repository's documentation.
SKIP_DIRS = {
    ".git", "node_modules", "target", "build", "out", "dist",
    ".gradle", ".idea", ".claude", "__pycache__", ".venv", "venv",
    # The CLI's own render workspace, which it gitignores. Every local render drops
    # a manifest there, and reporting it would put an untracked scratch diagram in
    # front of a reviewer. The committed copies live under a documentation directory.
    ".pr-lens",
}

# A manifest is small. Anything this size is something else wearing the name.
MAX_BYTES = 4 * 1024 * 1024

# Deltas on these decide whether a diagram is marked. Lanes and flows are
# containers, and a correct redraw leaves their deltas alone: a documentation
# copy can have every node, edge and message unchanged while its lane and its
# flows still say added. Counting those marks every correct documentation copy
# as a pull request copy.
MARKING_KINDS = ("nodes", "edges", "messages")


def read_json(path):
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def is_manifest(data):
    """A render manifest, with its nested fields the shapes describe() assumes.

    Checking `kind` alone let a manifest holding `"graph": "corrupt"` through, and
    the attribute access in describe() then raised and took the whole search down,
    hiding every valid diagram in the repository.
    """
    if not isinstance(data, dict) or data.get("kind") != MANIFEST_KIND:
        return False
    for field in ("graph", "renderer"):
        if field in data and not isinstance(data[field], dict):
            return False
    assets = data.get("assets", [])
    if not isinstance(assets, list):
        return False
    # Each asset's path is joined with the manifest's directory, so a non-string
    # here raised from os.path.join. The try in main() is the backstop, not the
    # mechanism: a manifest whose assets are the wrong shape is simply not one.
    return all(isinstance(a, dict) and isinstance(a.get("path", ""), str) for a in assets)


def find_manifests(root):
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if MANIFEST in filenames:
            path = Path(dirpath) / MANIFEST
            data = read_json(path)
            if is_manifest(data):
                hits.append((path, data))
    return sorted(hits, key=lambda pair: pair[0])


def graph_content_hash(doc):
    """The renderer's address for a graph document, recomputed.

    `manifest.graph.contentHash` is the only place the hash is stored, and a
    graph file carries none, so the pairing can only be checked by computing it.
    The renderer canonicalises with sorted keys and no spaces, then takes the
    first 32 hex characters of the sha256. Verified against the renderer's
    committed output in a real repository, which this reproduces exactly.
    """
    def scalar(value):
        # JSON.stringify prints the shortest round-trip form, so an integral float
        # is `1` there and `1.0` here. Matching that is what keeps a valid lens
        # from hashing differently and being called stale.
        if isinstance(value, float) and value.is_integer() and abs(value) < 2 ** 53:
            return str(int(value))
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    def canonical(value):
        if value is None or not isinstance(value, (dict, list)):
            return scalar(value)
        if isinstance(value, list):
            return "[" + ",".join(canonical(v) for v in value) + "]"
        pairs = sorted(value.items(), key=lambda kv: kv[0])
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + canonical(v)
                              for k, v in pairs) + "}"
    return hashlib.sha256(canonical(doc).encode("utf-8")).hexdigest()[:32]


def is_graph(graph):
    """A graph document whose collections are the arrays the census walks.

    The kind discriminator alone admitted `{"kind": "graph", "nodes": {}}`, which
    censuses to nothing and would report as a readable unmarked copy, and a
    non-iterable collection aborted the search outright.
    """
    if not isinstance(graph, dict) or graph.get("kind") != GRAPH_KIND:
        return False
    for field in ("nodes", "edges", "lanes", "flows"):
        elements = graph.get(field, [])
        # Elements too, not just the collection. Checking the container alone let
        # `nodes: ["corrupt"]` through, where the census silently drops the scalar
        # and the result reads as a clean documentation copy.
        if not isinstance(elements, list) or any(not isinstance(e, dict) for e in elements):
            return False
    for flow in graph.get("flows", []):
        messages = flow.get("messages", [])
        if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
            return False
    return True


def delta_census(graph):
    """How many of each element carry which delta, counted per kind.

    Reported whole rather than reduced to a verdict, because the marked rule comes
    from two files in one repository and the next counterexample should be visible
    instead of silently miscategorised.
    """
    graph = graph if isinstance(graph, dict) else {}
    flows = [f for f in graph.get("flows") or [] if isinstance(f, dict)]
    groups = {
        "nodes": graph.get("nodes") or [],
        "edges": graph.get("edges") or [],
        "messages": [m for f in flows for m in f.get("messages") or []],
        "lanes": graph.get("lanes") or [],
        "flows": flows,
    }
    return {kind: dict(Counter(e.get("delta") or "unspecified"
                               for e in elements if isinstance(e, dict)))
            for kind, elements in groups.items()}


def is_marked(census):
    """True, False, or None when any marking element failed to say.

    `unspecified` is not `unchanged`. An element with a missing or unrecognised
    delta leaves the whole verdict unknown, because the alternative is reporting
    a diagram as documentation on the strength of a field nobody filled in.
    """
    seen = [delta for kind in MARKING_KINDS for delta in census[kind]]
    if any(delta not in DELTAS for delta in seen):
        return None
    return any(delta != "unchanged" for delta in seen)


def describe(path, data, root):
    views = []
    for asset in data.get("assets") or []:
        if isinstance(asset, dict):
            # Resolved against the manifest's directory, because the caller compares
            # these with branch-scoped SVG paths and the manifest-relative form
            # cannot match one.
            relative = asset.get("path")
            views.append({
                "view": asset.get("view"),
                "lens": asset.get("lens"),
                "theme": asset.get("theme"),
                "path": relative,
                "assetPath": (os.path.relpath(
                    os.path.normpath(os.path.join(path.parent, relative)), root)
                    if relative else None),
                "animated": asset.get("animated"),
            })

    graph = read_json(path.parent / GRAPH)
    # A graph document is an object whose kind says so. Valid JSON that is not one,
    # a bare list or an empty object or some other document, censuses to nothing and
    # would otherwise report as a readable unmarked copy, which is the unsafe
    # direction again.
    graph = graph if is_graph(graph) else None
    # The manifest records the hash of the document it was rendered from, so an
    # edited, copied or stale graph beside it describes different pictures.
    # A mismatch says the marks cannot be trusted, not that the file cannot be
    # read, and it is equally consistent with this replication of the renderer's
    # hash being wrong. So the verdict goes unknown and the diagram stays
    # readable and linkable, rather than my own uncertainty hiding it.
    recorded = (data.get("graph") or {}).get("contentHash")
    paired = None if graph is None or not recorded else graph_content_hash(graph) == recorded
    census = delta_census(graph)
    flags = [v["animated"] for v in views]

    return {
        "path": str(path.relative_to(root)),
        "headSha": (data.get("graph") or {}).get("headSha"),
        "renderer": (data.get("renderer") or {}).get("version"),
        "schemaVersion": data.get("schemaVersion"),
        "views": views,
        "deltas": census,
        # None when the graph could not be read. An unreadable diagram is an unknown,
        # and calling it unmarked is what gets a pull request copy linked as
        # documentation of some other change.
        "marked": None if graph is None or paired is False else is_marked(census),
        "graphPaired": paired,
        # True wins over an unknown, because one asset saying it animates is proof
        # the rule was broken whatever the others fail to say. Otherwise any unknown
        # makes the whole answer unknown, including the no-assets case: absence is
        # not evidence the rule held, and the schema defaults a message to animated.
        # Only real booleans count. A string "false" is not a false, and reading it
        # as one claims the rule held on a value nobody validated.
        "animated": (True if any(f is True for f in flags)
                     else (None if not flags or any(not isinstance(f, bool) for f in flags)
                           else False)),
        "readable": graph is not None,
    }


def unreadable(path, root):
    """What a manifest reports when reading it raised."""
    return {
        "path": str(path.relative_to(root)),
        "headSha": None, "renderer": None, "schemaVersion": None,
        "views": [], "deltas": delta_census(None),
        "marked": None, "animated": None, "readable": False,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find PR Lens diagrams already in a repository.")
    ap.add_argument("root", nargs="?", default=".", help="repository root (default: cwd)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    records = []
    for path, data in find_manifests(root):
        try:
            records.append(describe(path, data, root))
        except Exception:
            # One unreadable file must never hide every valid diagram in the
            # repository. Field-by-field validation kept finding the next unchecked
            # field, so the search degrades that one manifest instead.
            records.append(unreadable(path, root))

    if args.json:
        print(json.dumps({"root": str(root), "count": len(records), "lenses": records}, indent=2))
        return 0

    if not records:
        print("No PR Lens diagrams in this repository.")
        return 0

    print(f"{len(records)} PR Lens diagram set(s) in {root}:\n")
    for r in records:
        print(f"- {r['path']}")
        if r["marked"] is None:
            copy = "copy unknown"
        else:
            copy = "pull request copy" if r["marked"] else "documentation copy"
        print(f"    {copy}, drawn against {r['headSha'] or 'no recorded commit'}")
        for v in r["views"]:
            # The asset path, not just the view name, because the skills tell a reader
            # to run `git ls-files --error-unmatch` on every one of these and the
            # manifest path alone does not let them.
            print(f"    {v['lens']}/{v['view']} ({v['theme']})  {v['assetPath'] or 'no path'}")
        if not r["readable"]:
            print(f"    no {GRAPH} beside it, so the marks could not be read")
        if r["animated"]:
            print("    animated, which this repository's rules turn off")
        elif r["animated"] is None:
            print("    no asset records whether it animates")
    print("\nLink an existing diagram rather than drawing a rival to it.")
    print("Check the commit it was drawn against before linking it as documentation.")
    print("State what this search found even when it found nothing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
