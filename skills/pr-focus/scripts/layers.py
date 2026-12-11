"""Sorting changed code into bands.

Three things decide a band: which architecture style the project uses, what the project calls each layer, and in
which order the layers sit. The order comes from the dependency graph and nothing else, except that driven
adapters sit last, because in a hexagon they depend on the domain by design while the domain never names them.
The names come from the project: an explicit rule list in the content file (read from ArchUnit, Konsist or the
module layout), else the package or module names themselves. A project with no recognisable structure gets
unnamed bands, one per package, in dependency order."""
import re
from collections import defaultdict

import lang

# Segment names that mark a layer. The value ranks the layer from the outside in and is only a tie-break
# between two layers that have no dependency between them.
LAYER_WORDS = {}
for _rank, _words in {
    1: "controller controllers web rest api resource resources endpoint endpoints presentation ui view views handler handlers "
       "listener listeners consumer consumers grpc graphql cli rpc facade facades inbound",
    2: "application usecase usecases services service",
    3: "domain model models entity entities",
    4: "repository repositories persistence dao store storage db database client clients gateway gateways integration "
       "integrations outbound",
    0: "infrastructure config configuration assembly wiring bootstrap",
}.items():
    for _w in _words.split():
        LAYER_WORDS[_w] = _rank

ADAPTER_WORDS = {"adapter", "adapters", "port", "ports"}
HEXAGON_SHARE = 0.25   # of the files in layer packages, the share in adapter or port packages from which a project reads as a hexagon
DRIVING = set("in inbound driving primary web rest api controller controllers listener listeners consumer consumers grpc graphql cli".split())
DRIVEN = set("out outbound driven secondary persistence db database repository repositories client clients gateway gateways messaging storage".split())
PIN_ORDER = {"driving": 0, None: 1, "core": 1, "driven": 2}


def title(words):
    s = " ".join(words).replace("_", " ").replace("-", " ")
    return s[:1].upper() + s[1:]


def pattern_regex(p):
    """An ArchUnit style package pattern ('..adapter.in..') or a path glob ('adapter/in', '**/adapter/**') as a regex over 'a/b/c'."""
    p = p.strip()
    esc = lambda x: "".join(".*" if t == "**" else "[^/]*" if t == "*" else re.escape(t) for t in re.split(r"(\*\*|\*)", x) if t)
    if "/" in p or "**" in p:
        return re.compile(rf"(?:^|/){esc(p.strip('/'))}(?:/|$)")
    parts = [esc(x.replace(".", "/")) for x in p.split("..") if x]
    body = "/(?:.*/)?".join(parts)
    head = "(?:.*/)?" if p.startswith("..") else "^"
    tail = "(?:/.*)?$" if p.endswith("..") else "$"
    return re.compile(head + body + tail)


def common_root(pkgs, share=0.8):
    """The package prefix that at least `share` of the files sit under, stopping where the layers start."""
    root = ()
    while True:
        counts = defaultdict(int)
        for p in pkgs:
            if p[:len(root)] == root and len(p) > len(root):
                counts[p[len(root)]] += 1
        if not counts:
            return root
        seg = max(sorted(counts), key=lambda k: counts[k])
        if counts[seg] / len(pkgs) >= share and seg.lower() not in LAYER_WORDS and seg.lower() not in ADAPTER_WORDS:
            root += (seg,)
        else:
            return root


def classify_segments(segs):
    """(prefix, layer key, layer name, role, rank, rest) for the first layer word found, else None."""
    for i, s in enumerate(segs):
        w = s.lower()
        if w in ADAPTER_WORDS and i + 1 < len(segs):
            nxt = segs[i + 1].lower()
            role = "driving" if nxt in DRIVING else "driven" if nxt in DRIVEN else None
            if w.startswith("port"):
                role = None
            return segs[:i], f"{w}/{nxt}", title([s, segs[i + 1]]), role, 3 if w.startswith("port") else (1 if role == "driving" else 4), segs[i + 2:]
        if w in LAYER_WORDS:
            return segs[:i], w, title([s]), None, LAYER_WORDS[w], segs[i + 1:]
    return None


class Classifier:
    """Decides group, layer and role of every main file from the whole project's package layout."""

    def __init__(self, src, rules=None):
        self.src = src
        self.rules = [(pattern_regex(p), r) for r in (rules or []) for p in r.get("match", [])]
        self.modules = defaultdict(list)
        self.pkg_of = {}
        for f in src.main_code_files():
            adapter = lang.adapter(f)
            found = adapter.PACKAGE_LAYERS and adapter.split_module(f)
            if not found:
                continue
            mod, rel = found
            pkg = ()
            for t in src.lines(f)[:60]:
                p = adapter.package_of([t])
                if p:
                    pkg = tuple(p.split("."))
                    break
            else:
                pkg = tuple(x for x in rel.split("/")[:-1])
            self.modules[mod].append((f, pkg))
            self.pkg_of[f] = (mod, pkg)
        self.root = {mod: common_root([p for _, p in fs]) for mod, fs in self.modules.items()}
        self.style = {mod: self._style(mod) for mod in self.modules}

    def _style(self, mod):
        files = self.modules[mod]
        root = self.root[mod]
        cls = [classify_segments(list(p[len(root):]) if p[:len(root)] == root else list(p)) for _, p in files]
        layered = [c for c in cls if c]
        if not layered:
            tops = {p[len(root)] for _, p in files if len(p) > len(root) and p[:len(root)] == root}
            return "feature-folders" if len(tops) >= 2 else "unstructured"
        at_top = sum(1 for c in layered if not c[0])
        if at_top / max(1, len(files)) >= 0.5:
            names = {c[1] for c in layered}
            hexa = any("/" in n and n.split("/")[0] in ADAPTER_WORDS for n in names) or ({"domain", "application"} <= names and any(n.startswith("adapter") for n in names))
            # A few adapter or port packages beside a service, web and entity core is a layered project with one
            # hexagonal corner, so the adapters and ports must be a real share of the files in layer packages.
            share = sum(1 for c in layered if c[1].split("/")[0] in ADAPTER_WORDS) / len(layered)
            return "hexagonal" if hexa and share >= HEXAGON_SHARE else "layered"
        return "feature-folders"

    def style_of_project(self, paths):
        styles = [self.style[self.pkg_of[p][0]] for p in paths if p in self.pkg_of]
        return max(set(styles), key=styles.count) if styles else "unstructured"

    def place(self, path):
        """dict(group, layer, name, role, rank, pkg, module) for a main code file. A file outside any package layout, as
        every file of a language without package layers is, sits in its directory."""
        if path not in self.pkg_of:
            directory = path.rpartition("/")[0]
            return dict(group="", layer=f"dir:{directory}", name="", role=None, rank=2, pkg=directory, module="")
        mod, pkg = self.pkg_of[path]
        root = self.root[mod]
        segs = list(pkg[len(root):]) if pkg[:len(root)] == root else list(pkg)
        rel_pkg = "/".join(segs)
        full = "/".join(pkg)
        base = dict(group="", layer="", name="", role=None, rank=2, pkg=rel_pkg, module=mod)
        for rx, rule in self.rules:
            if rx.search(full):
                return {**base, "layer": rule["name"], "name": rule["name"], "role": rule.get("role"), "rank": rule.get("rank", 2)}
        c = classify_segments(segs)
        if self.style[mod] == "feature-folders":
            group = "/".join(c[0]) if c else (segs[0] if segs else "")
            if c:
                return {**base, "group": group, "layer": c[1], "name": c[2], "role": c[3], "rank": c[4]}
            return {**base, "group": group}
        if c:
            return {**base, "layer": c[1], "name": c[2], "role": c[3], "rank": c[4]}
        ml = self._module_layer(mod)
        if ml:
            return {**base, "layer": ml[0], "name": ml[1], "rank": ml[2]}
        return base

    def _module_layer(self, mod):
        """A Gradle or Maven module named after a layer, such as order-domain, is that layer."""
        if not mod:
            return None
        base = mod.rsplit("/", 1)[-1]
        for tok in re.split(r"[-_.]", base):
            if tok.lower() in LAYER_WORDS:
                return base, base, LAYER_WORDS[tok.lower()]
        return None


def eades(nodes, weight, key):
    """Order nodes so that, as far as the graph allows, every edge (a, b) has a before b. Greedy feedback arc ordering:
    peel sources to the front and sinks to the back, and when only a cycle is left, take the node that points out most."""
    remaining, front, back = set(nodes), [], []
    out = lambda n: sum(weight.get((n, m), 0) for m in remaining if m != n)
    inn = lambda n: sum(weight.get((m, n), 0) for m in remaining if m != n)
    while remaining:
        moved = True
        while moved:
            moved = False
            for n in sorted(remaining, key=key):
                if out(n) == 0:
                    back.append(n)
                    remaining.discard(n)
                    moved = True
                    break
            for n in sorted(remaining, key=key):
                if inn(n) == 0:
                    front.append(n)
                    remaining.discard(n)
                    moved = True
                    break
        if remaining:
            n = max(sorted(remaining, key=key), key=lambda n: out(n) - inn(n))
            front.append(n)
            remaining.discard(n)
    return front + back[::-1]


def common_prefix(a, b):
    pa, pb = [x for x in a.split("/") if x], [x for x in b.split("/") if x]
    out = []
    for x, y in zip(pa, pb):
        if x != y:
            break
        out.append(x)
    return out


def common_prefix_all(pkgs):
    cur = pkgs[0].split("/") if pkgs else []
    for p in pkgs[1:]:
        cur = common_prefix("/".join(cur), p)
    return "/".join(x for x in cur if x)


def split_by_depth(paths, weight, per_band):
    """One layer too big for one band, cut into bands by how far each file sits below the top of the layer's own dependencies."""
    order = eades(paths, weight, key=lambda p: p)
    pos = {p: i for i, p in enumerate(order)}
    depth = {}
    for p in order:
        depth[p] = max([depth[a] + 1 for a in order if a in depth and weight.get((a, p)) and pos[a] < pos[p]] or [0])
    levels = [[p for p in order if depth[p] == d] for d in range(max(depth.values()) + 1)]
    levels = [l for l in levels if l]
    target = max(1, -(-len(paths) // per_band))
    while len(levels) > target:
        i = min(range(len(levels) - 1), key=lambda i: len(levels[i]) + len(levels[i + 1]))
        levels[i:i + 2] = [levels[i] + levels[i + 1]]
    return levels


def split_names(name, chunks, placed):
    """Distinct names for the bands one layer is cut into. A band takes the layer name and the package below the layer, such as
    `Domain model`, when more than two thirds of its files are in that package, and the layer name alone otherwise. `part 1`,
    `part 2` are added where two bands still share a name."""
    if len(chunks) < 2 or not name:
        return [name] * len(chunks)
    common = common_prefix_all([placed[p]["pkg"] for c in chunks for p in c])
    depth = len([x for x in common.split("/") if x])
    names = []
    for chunk in chunks:
        below = [placed[p]["pkg"].split("/")[depth] for p in chunk if len(placed[p]["pkg"].split("/")) > depth]
        top = max(sorted(set(below)), key=below.count) if below else ""
        # A band named after a package that a third of its files are not in tells the reader the wrong place to look
        names.append(f"{name} {top}" if top and below.count(top) * 3 > len(chunk) * 2 else name)
    for n in set(names):
        same = [i for i, x in enumerate(names) if x == n]
        if len(same) > 1:
            for k, i in enumerate(same, 1):
                names[i] = f"{n}, part {k}"
    return names


def build_bands(placed, file_edges, per_band=8):
    """placed: {path: place dict}. file_edges: [(a, b)] a uses b. Returns bands from top to bottom, each
    dict(id, group, name, layer, role, pkg, paths), and the edges that point against the band order.

    Groups (features) are ordered by the dependencies between them, the layers of a group by the dependencies between
    layers, and a layer with more than `per_band` files is cut into bands by dependency depth."""
    layer_of = {p: (v["group"], v["layer"]) for p, v in placed.items()}
    w_layer, w_group, w_file = defaultdict(int), defaultdict(int), defaultdict(int)
    for a, b in file_edges:
        if a not in layer_of or b not in layer_of or a == b:
            continue
        w_file[(a, b)] += 1
        (ga, la), (gb, lb) = layer_of[a], layer_of[b]
        if ga != gb:
            w_group[(ga, gb)] += 1
        elif la != lb:
            w_layer[((ga, la), (gb, lb))] += 1
    info = {}
    for p, v in placed.items():
        info.setdefault((v["group"], v["layer"]), dict(name=v["name"], role=v["role"], rank=v["rank"]))
    bands = []
    for g in eades(sorted({k[0] for k in info}), w_group, key=lambda g: (g == "", g)):
        layers = [k for k in info if k[0] == g]
        ordered = eades(layers, w_layer, key=lambda l: (info[l]["rank"], l))
        ordered.sort(key=lambda l: PIN_ORDER.get(info[l]["role"], 1))
        for l in ordered:
            paths = sorted(p for p, k in layer_of.items() if k == l)
            chunks = [paths] if len(paths) <= per_band else split_by_depth(paths, w_file, per_band)
            names = split_names(info[l]["name"], chunks, placed)
            for chunk, name in zip(chunks, names):
                pkgs = sorted({placed[p]["pkg"] for p in chunk})
                bands.append(dict(group=g, layer=l[1], name=name, role=info[l]["role"],
                                  pkg=common_prefix_all(pkgs), paths=chunk))
    for i, b in enumerate(bands):
        b["id"] = f"b{i}"
    index = {path: i for i, b in enumerate(bands) for path in b["paths"]}
    role = {path: b["role"] for b in bands for path in b["paths"]}
    against = sorted({(a, b) for a, b in file_edges if a in index and b in index and index[b] < index[a] and role[a] != "driven"})
    return bands, against
