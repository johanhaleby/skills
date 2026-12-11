"""How a change alters the schema Flyway migrates: the migrations of the merge base are replayed to say what the database
holds, and the new ones are judged against it. It runs only where a build file depends on Flyway or a `db/migration`
directory holds migrations."""
import flyway_files
import flyway_rules
import sql_dialects
import stored


def ordered(files):
    """The paths in the order Flyway runs them: versioned by version, then repeatable by description. Undo files never run."""
    versioned = sorted((n["version"], p) for p, n in files.items() if n["kind"] == "versioned")
    repeatable = sorted((n["description"], p) for p, n in files.items() if n["kind"] == "repeatable")
    return [p for _, p in versioned + repeatable]


def version_text(version):
    return "V" + ".".join(map(str, version))


class Set:
    """One migration set at the merge base and at the head."""

    def __init__(self, key, base_src, src, before, after, out):
        self.module = key
        self.base_src, self.src, self.out = base_src, src, out
        self.before, self.after = before["files"], after["files"]
        base_src.preload(sorted(n.get("at", p) for p, n in self.before.items()))
        src.preload(sorted(self.after))
        self.config = (after if self.after else before)["config"]
        paths = sorted(self.after or self.before)
        self.dialect = flyway_files.dialect(src if self.after else base_src, self.module, paths)
        self.profile = sql_dialects.PROFILES[self.dialect]
        self.name = key or flyway_files.DEFAULT_LOCATION

    def add(self, rule, level, what, reason, before=None, after=None, path=None, line=1, side="head", ident=None):
        self.out["findings"].append(stored.finding("flyway", rule, level, f"{self.name}/{ident or what}", what, reason,
                                                   before, after, [stored.evidence(path, line, side)]))

    def base_text(self, path):
        """The merge base's content of a migration, read where it was before any move."""
        return self.text(self.base_src, self.before[path].get("at", path))

    def text(self, src, path):
        return "\n".join(src.lines(path))

    def run(self):
        for location in self.config["unread_locations"]:
            self.out["limitations"].append(f"The location `{location}` of `{self.name}` could not be read, so only the other "
                                           "locations are judged.")
        if self.dialect == "generic":
            self.out["limitations"].append(f"No database could be told for `{self.name}`, so its SQL is read with the generic "
                                           "profile.")
        changed = [p for p in sorted(self.before) if p not in self.after or self.base_text(p) != self.text(self.src, p)]
        new = {p: n for p, n in self.after.items() if p not in self.before}
        self.edited(changed)
        self.java(sorted(new) + [p for p in changed if p in self.after])
        self.versions(new)
        self.statements(new, changed)

    def edited(self, changed):
        validate = self.config["validate_on_migrate"]
        for path in changed:
            gone = path not in self.after
            if self.before[path]["kind"] != "versioned" or (not gone and not path.endswith(".sql")):
                continue
            did = "deleted" if gone else "edited"
            if validate is True:
                level, reason = "breaking", f"An applied migration is {did}, so validation fails and the deploy stops."
            elif validate is False and gone:
                level, reason = "breaking", ("A versioned migration is deleted with validation off, so fresh databases skip "
                                             "a migration that existing databases already ran.")
            elif validate is False:
                level, reason = "breaking", (f"An applied migration is {did} with validation off, so databases that already ran it "
                                             "never see the change.")
            else:
                level, reason = "check", f"An applied migration is {did}, and whether Flyway validates could not be read."
            self.add("F1", level, path.rsplit("/", 1)[-1], reason, path=path, side="base" if gone else "head")

    def java(self, paths):
        for path in paths:
            if path.endswith((".java", ".kt")):
                self.add("F4", "check", path.rsplit("/", 1)[-1], "A migration written in code, whose statements are not read.",
                         path=path)
                self.out["not_checked"].append(dict(path=path, reason="a Flyway migration written in code"))

    def versions(self, new):
        versioned = {p: n["version"] for p, n in self.after.items() if n["kind"] == "versioned"}
        highest = max((n["version"] for n in self.before.values() if n["kind"] == "versioned"), default=None)
        validate, out_of_order = self.config["validate_on_migrate"], self.config["out_of_order"]
        for path, version in sorted(versioned.items()):
            if path in self.before and "at" not in self.before[path]:
                continue
            name = path.rsplit("/", 1)[-1]
            shared = sorted(p for p, v in versioned.items() if v == version and p != path)
            if shared:
                self.add("F3", "breaking", version_text(version),
                         f"`{name}` shares its version with `{shared[0].rsplit('/', 1)[-1]}`, and Flyway refuses to start.", path=path)
            elif path in new and highest is not None and version <= highest:
                if out_of_order is False and validate is True:
                    level, reason = "breaking", ("The version is not above the highest applied one, so validation fails and the "
                                                 "deploy stops.")
                elif out_of_order is False and validate is False:
                    level, reason = "breaking", ("The version is not above the highest applied one, so databases past it skip the "
                                                 "migration.")
                else:
                    level, reason = "check", ("The version is not above the highest applied one, and it runs only where out of order "
                                              "migrations are on.")
                self.add("F2", level, name, reason, before=version_text(highest), after=version_text(version), path=path)

    def statements(self, new, changed):
        db = flyway_rules.Database()
        for path in ordered(self.before):
            if not path.endswith(".sql"):
                db.partial = True
                continue
            for o in sql_dialects.parse(self.base_text(path), self.dialect):
                db.apply(o, existing=True)
        for name, table in sorted(db.tables.items()):
            if not table.followed:
                self.out["limitations"].append(f"The history of table `{name}` could not be followed, so findings that depend on "
                                               "the previous schema are checks.")
        # A repeatable migration runs again when it changes, so it is judged like a new one
        again = {p: self.after[p] for p in changed if p in self.after and self.after[p]["kind"] == "repeatable"}
        for path in ordered({**new, **again}):
            if not path.endswith(".sql"):
                continue
            report = lambda rule, level, what, reason, before, after, line, path=path: self.add(
                rule, level, what, reason, before, after, path=path, line=line,
                ident=f"{path.rsplit('/', 1)[-1]}/{what}" if rule in ("F13", "F15") else what)
            flyway_rules.Judge(db, self.profile["capabilities"], self.config["init_sql"], report).run(
                sql_dialects.parse(self.text(self.src, path), self.dialect))


def renamed_modules(base_src, src, before, after):
    """A module carries its history when its migrations move together unchanged under the same Flyway configuration."""
    old_files, new_files = base_src.all_files(), set(src.all_files())
    removed = [key for key in before.keys() - after.keys()
               if key and not any(p.startswith(key + "/") for p in new_files)]
    added = [key for key in after.keys() - before.keys()
             if key and not any(p.startswith(key + "/") for p in old_files)]
    matches = []
    for old in removed:
        paths = sorted(before[old]["files"])
        for new in added:
            if before[old]["config"] != after[new]["config"]:
                continue
            targets = [new + path[len(old):] for path in paths]
            if not all(target in after[new]["files"] for target in targets):
                continue
            if all(base_src.lines(path) == src.lines(target) for path, target in zip(paths, targets)):
                matches.append((old, new))
    return {old: new for old, new in matches
            if sum(a == old for a, _ in matches) == sum(b == new for _, b in matches) == 1}


def moved(base_src, src, before, after):
    """Carry an unchanged migration's base entry to its new path within the same history."""
    renamed = renamed_modules(base_src, src, before, after)
    old = {p: (key, n) for key, one in before.items() for p, n in one["files"].items()}
    new = {p: (key, n) for key, one in after.items() for p, n in one["files"].items()}
    added = sorted(p for p in new if p not in old)
    for path in sorted(p for p in old if p not in new):
        key, name = old[path]
        for target in added:
            to, to_name = new[target]
            if to != key and (renamed.get(key) != to or target != to + path[len(key):]):
                continue
            if name == to_name and path.rpartition(".")[2] == target.rpartition(".")[2] and base_src.lines(path) == src.lines(target):
                added.remove(target)
                del before[key]["files"][path]
                before.setdefault(to, dict(files={}, config=after[to]["config"]))["files"][target] = dict(name, at=path)
                break
    return {key: one for key, one in before.items() if one["files"]}


def extract(src):
    base_src = src.base_source()
    if not (flyway_files.applies(src) or (base_src and flyway_files.applies(base_src))):
        return None
    out = dict(name="flyway", config={}, limitations=[], not_checked=[], findings=[])
    if not base_src:
        return out
    before, after = flyway_files.migration_sets(base_src), flyway_files.migration_sets(src)
    before = moved(base_src, src, before, after)
    for key in sorted(set(before) | set(after)):
        empty = dict(files={}, config=None)
        one = Set(key, base_src, src, before.get(key, empty), after.get(key, empty), out)
        out["config"][one.name] = dict(one.config, dialect=one.dialect)
        one.run()
    out["findings"] = stored.merged(out["findings"])
    return out
