"""Which files of a repository are Flyway migrations, how each module configures Flyway, and which database it runs on.

Naming: `V<version>__<description>` runs once, `R__<description>` again whenever it changes, `U<version>__<description>`
undoes, and Java classes follow the same names:
https://documentation.red-gate.com/flyway/flyway-concepts/migrations/versioned-migrations
https://documentation.red-gate.com/flyway/flyway-concepts/migrations/repeatable-migrations
https://documentation.red-gate.com/flyway/flyway-concepts/migrations/java-based-migrations
The description is optional, and version parts compare as numbers with `_` equal to `.` and trailing zeros dropped, as in
`ResourceNameParser` and `MigrationVersion` of flyway-core.

Config keys and their defaults (`validateOnMigrate` on, `outOfOrder` off, `classpath:db/migration`):
https://documentation.red-gate.com/flyway/reference/configuration/flyway-namespace/flyway-validate-on-migrate-setting
https://documentation.red-gate.com/flyway/reference/configuration/flyway-namespace/flyway-out-of-order-setting
https://documentation.red-gate.com/flyway/reference/configuration/flyway-namespace/flyway-locations-setting
https://docs.spring.io/spring-boot/appendix/application-properties/index.html"""
import re

import sql_dialects

NAME = re.compile(r"^(?:(?P<kind>[VU])(?P<version>\d+(?:[._]\d+)*)(?:__(?P<description>.*))?|R__(?P<repeatable>.+))"
                  r"\.(?:sql|java|kt)$")
BUILD_FILE = re.compile(r"(^|/)(pom\.xml|build\.gradle(\.kts)?)$")
CONFIG_FILE = re.compile(r"(^|/)src/main/resources/(config/)?application[^/]*\.(properties|ya?ml)$")
DEPENDENCY = re.compile(r"flyway", re.I)
DEFAULT_LOCATION = "db/migration"


def parse_name(filename):
    m = NAME.match(filename)
    if not m:
        return None
    if m.group("repeatable"):
        return dict(kind="repeatable", version=None, description=m.group("repeatable"))
    parts = [int(p) for p in re.split(r"[._]", m.group("version"))]
    while len(parts) > 1 and not parts[-1]:
        parts.pop()
    return dict(kind="versioned" if m.group("kind") == "V" else "undo", version=tuple(parts),
                description=m.group("description") or "")


def module_of(path, builds):
    """The nearest directory above `path` that holds a build file, "" for the root."""
    parts = path.split("/")[:-1]
    while parts:
        if "/".join(parts) in builds:
            return "/".join(parts)
        parts.pop()
    return ""


def yaml_pairs(lines):
    """{dotted key: value} of the plain keys of a YAML file, a list joined with commas."""
    out, stack = {}, []
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text == "---":
            stack = []
            continue
        indent = len(line) - len(line.lstrip())
        if text.startswith("- "):
            while stack and stack[-1][0] > indent:
                stack.pop()
            if stack:
                key = ".".join(k for _, k in stack)
                out[key] = ",".join(filter(None, [out.get(key), text[2:].strip().strip("\"'")]))
            continue
        m = re.match(r"([^:]+):(?:\s+(.*))?$", text)
        if not m:
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, m.group(1).strip().strip("\"'")))
        value = re.sub(r"\s+#.*$", "", m.group(2) or "").strip()
        if value:
            out[".".join(k for _, k in stack)] = value.strip("\"'[]")
    return out


def property_pairs(lines):
    out = {}
    for line in lines:
        m = re.match(r"\s*([^#!\s][^=:\s]*)\s*[=:]\s*(.*?)\s*$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


KEYS = {"validate_on_migrate": ("validate-on-migrate", "validateOnMigrate"), "out_of_order": ("out-of-order", "outOfOrder"),
        "locations": ("locations",), "init_sql": ("init-sqls", "initSqls", "init-sql")}


PROFILE_FILE = re.compile(r"application-[^/]*$")
PROFILE_KEYS = ("spring.config.activate.on-profile", "spring.profiles")


def documents(path, lines):
    """[(pairs, profile only)] of a config file, one per document."""
    parts, cur = [], []
    properties = path.endswith(".properties")
    for line in lines:
        if line.strip() == ("#---" if properties else "---"):
            parts.append(cur)
            cur = []
        else:
            cur.append(line)
    out = []
    for part in parts + [cur]:
        pairs = property_pairs(part) if properties else yaml_pairs(part)
        out.append((pairs, bool(PROFILE_FILE.search(path)) or any(k.startswith(p) for k in pairs for p in PROFILE_KEYS)))
    return out


def items(value):
    return [one for v in value.split(",") if (one := v.strip().strip("[]\"' "))]


def config(src, module, builds):
    """{validate_on_migrate, out_of_order, locations, init_sql, unread_locations} of one module, each a value or "unknown". A
    key that only a profile sets leaves the default possible too."""
    found = {key: set() for key in KEYS}
    always = set()      # keys set whatever profile runs
    wanted = [p for p in src.all_files() if (CONFIG_FILE.search(p) or (p.endswith((".java", ".kt")) and "src/main/" in p))
              and module_of(p, builds) == module]
    src.preload(wanted)
    for path in wanted:
        if CONFIG_FILE.search(path):
            for pairs, profile_only in documents(path, src.lines(path)):
                for key, names in KEYS.items():
                    for name in names:
                        value = pairs.get(f"spring.flyway.{name}")
                        if value is None and key == "locations":
                            value = ",".join(v for k, v in pairs.items() if k.startswith(f"spring.flyway.{name}[")) or None
                        if value is not None:
                            found[key].add(value)
                            if not profile_only:
                                always.add(key)
        else:
            text = "\n".join(src.lines(path))
            if "Flyway" not in text:
                continue
            for key, method in (("validate_on_migrate", "validateOnMigrate"), ("out_of_order", "outOfOrder"),
                                ("locations", "locations"), ("init_sql", "initSql")):
                for argument in re.findall(rf"\.{method}\(\s*([^)]*?)\s*\)", text):
                    strings = re.findall(r'"([^"]*)"', argument)
                    found[key].add(",".join(strings) if strings else f"${{{argument}}}" if key == "locations" else argument)
                    always.add(key)

    def flag(key, default):
        values = {v.strip().lower() for v in found[key]}
        if values and key not in always:
            values.add(str(default).lower())
        if not values:
            return default
        return (values == {"true"}) if values in ({"true"}, {"false"}) else "unknown"

    named = {one for v in found["locations"] for one in items(v)}
    unread = sorted(one for one in named if "${" in one)
    locations = named - set(unread)
    if "locations" not in always or unread:
        locations.add(f"classpath:{DEFAULT_LOCATION}")
    return dict(validate_on_migrate=flag("validate_on_migrate", True), out_of_order=flag("out_of_order", False),
                locations=sorted(locations), init_sql="; ".join(sorted(found["init_sql"])) or None, unread_locations=unread)


def location_path(location):
    """The directory a location names, as it appears inside a repository path."""
    path = re.sub(r"^(classpath|filesystem):", "", location).split("*")[0].strip("/")
    return path.removeprefix("./")


def location_pattern(where):
    """`{vendor}` and its like stand for any one directory."""
    return re.compile("(^|/)" + re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(where)) + "/")


def migration_sets(src):
    """{module: dict(config, files={path: parsed name})} of one revision. A module has one Flyway history, whatever its
    locations. Where no build file tells modules apart, the directory above the location does."""
    files = src.all_files()
    builds = {p.rpartition("/")[0] for p in files if BUILD_FILE.search(p)}
    named = [(p, n) for p in files if (n := parse_name(p.rsplit("/", 1)[-1])) and "src/test/" not in p]
    sets, configs = {}, {}
    src.preload([p for p, _ in named])
    for path, name in named:
        module = module_of(path, builds)
        if module not in configs:
            configs[module] = config(src, module, builds)
        for location in configs[module]["locations"]:
            where = location_path(location)
            m = where and location_pattern(where).search(path)
            if m:
                key = module
                if module not in builds:
                    key = re.sub(r"(^|/)src/main/(resources|java|kotlin)$", "", path[:m.start()])
                one = sets.setdefault(key, dict(config=configs[module], files={}))
                one["files"][path] = name
                break
    return sets


def applies(src):
    """Whether a build file depends on Flyway or a `db/migration` directory holds a migration."""
    files = src.all_files()
    if any(f"/{DEFAULT_LOCATION}/" in f"/{p}" and parse_name(p.rsplit("/", 1)[-1]) for p in files):
        return True
    builds = [p for p in files if BUILD_FILE.search(p) or p.endswith(".versions.toml")]
    src.preload(builds)
    return any(DEPENDENCY.search(line) for p in builds for line in src.lines(p))


def dialect(src, module, paths):
    """The profile of a migration set. The build file decides, then the JDBC URLs, then the SQL, and a level decides only when
    exactly one profile matches there."""
    files = src.all_files()
    builds = {p.rpartition("/")[0] for p in files if BUILD_FILE.search(p)}
    own = [p for p in files if module_of(p, builds) == module]
    read = lambda wanted: "\n".join("\n".join(src.lines(p)) for p in wanted)
    # A dependency may be declared by a parent build file rather than the module's own
    above = [p for p in files if BUILD_FILE.search(p) and module != p.rpartition("/")[0]
             and (not p.rpartition("/")[0] or module.startswith(p.rpartition("/")[0] + "/"))]
    levels = (("artifacts", read(p for p in own if BUILD_FILE.search(p))),
              ("artifacts", read(above)),
              ("urls", read(p for p in own if CONFIG_FILE.search(p))),
              ("tells", read(p for p in paths if p.endswith(".sql") and p in files)))
    for level, text in levels:
        matches = []
        for name, profile in sql_dialects.PROFILES.items():
            wanted = profile["detect"][level]
            if level == "tells":
                hit = any(re.search(w, text, re.I) for w in wanted)
            else:
                hit = any(w in text for w in wanted)
            if hit:
                matches.append(name)
        if len(matches) == 1:
            return matches[0]
    return "generic"
