"""How a change alters what a Spring Data MongoDB service has stored: a snapshot of the mapped classes at the merge base and at
the head, and one function of rules over the two. It runs only where a build file declares Spring Data MongoDB.

The mapping it reads follows the Spring Data MongoDB reference. A property named `id`, or annotated `@Id`, is `_id`, and the
class name with its first letter lower-cased is the collection of a class that names none:
https://docs.spring.io/spring-data/mongodb/reference/mongodb/mapping/mapping.html
`_class` holds the fully qualified name, or the `@TypeAlias`, and is how a value behind an interface or abstract type is read:
https://docs.spring.io/spring-data/mongodb/reference/mongodb/converters-type-mapping.html"""
import re
from dataclasses import replace
from types import SimpleNamespace

import jvm_types
import lang
import stored

ARTIFACTS = ("spring-boot-starter-data-mongodb", "spring-data-mongodb")
BUILD_FILE = re.compile(r"(^|/)(pom\.xml|[^/]*\.gradle(\.kts)?|[^/]*\.versions\.toml)$")
OTHER_READERS = "Other repositories may read the same collections, and they are not read here."
INDEX_CALL = re.compile(r"\b(indexOps|createIndex|ensureIndex|createIndexes)\b")
RAW_DOCUMENT = re.compile(r"\borg\.bson\.Document\b")

SCALARS = {
    "Int": "int", "int": "int", "Integer": "int", "Long": "long", "long": "long", "Short": "short", "short": "short",
    "Byte": "byte", "byte": "byte", "Double": "double", "double": "double", "Float": "float", "float": "float",
    "Boolean": "boolean", "boolean": "boolean", "Char": "char", "char": "char", "Character": "char", "String": "string",
    "BigDecimal": "decimal", "BigInteger": "biginteger", "UUID": "uuid", "ObjectId": "objectid", "Instant": "instant",
    "Date": "date", "LocalDate": "localdate", "LocalTime": "localtime", "LocalDateTime": "localdatetime",
    "ZonedDateTime": "zoneddatetime", "OffsetDateTime": "offsetdatetime", "Duration": "duration", "ZoneId": "zoneid",
    "Currency": "currency", "Locale": "locale", "URI": "uri", "URL": "url",
}
PRIMITIVES = {"int", "long", "short", "byte", "double", "float", "boolean", "char"}
WIDENINGS = {("byte", "short"), ("byte", "int"), ("byte", "long"), ("short", "int"), ("short", "long"), ("int", "long"),
             ("int", "double"), ("float", "double")}
COLLECTIONS = {"List", "Set", "Collection", "Iterable", "MutableList", "MutableSet", "ArrayList", "HashSet", "LinkedHashSet",
               "SortedSet", "Array", "Queue", "Deque", "LinkedList", "TreeSet", "IntArray", "LongArray"}
MAPS = {"Map", "MutableMap", "HashMap", "LinkedHashMap", "SortedMap", "TreeMap", "ConcurrentHashMap"}
OPAQUE = {"Any", "Object", "*"}
MONGODB_PACKAGE = "org.springframework.data.mongodb"
MAPPING_PACKAGE = f"{MONGODB_PACKAGE}.core.mapping"
KNOWN_MAPPING_ANNOTATIONS = {
    f"{MAPPING_PACKAGE}.Field",
    f"{MAPPING_PACKAGE}.MongoId",
    "org.springframework.data.elasticsearch.annotations.Field",
}
FIELD_TYPE = f"{MAPPING_PACKAGE}.FieldType"
BSON_TARGETS = {"IMPLICIT", "DOUBLE", "STRING", "ARRAY", "BINARY", "OBJECT_ID", "BOOLEAN", "DATE_TIME", "PATTERN", "SCRIPT",
                "INT32", "TIMESTAMP", "INT64", "DECIMAL128"}
BSON_NUMERIC = {"INT32", "INT64", "DOUBLE", "DECIMAL128"}
NATIVE_BSON = {
    "byte": "INT32", "short": "INT32", "int": "INT32", "long": "INT64", "float": "DOUBLE", "double": "DOUBLE",
    "string": "STRING", "char": "STRING", "enum": "STRING", "objectid": "OBJECT_ID", "boolean": "BOOLEAN", "date": "DATE_TIME",
}


def applies(src):
    builds = [p for p in src.all_files() if BUILD_FILE.search(p)]
    src.preload(builds)
    return any(a in line for p in builds for line in src.lines(p) for a in ARTIFACTS)


def text_of(tokens):
    return "".join(t.text for t in tokens)


def bson_mapping(field, mongo_id, scope, name, described):
    """The conversion target and the BSON representation it gives this property, if known."""
    target = "IMPLICIT"
    if field:
        tokens = field.args.get("targetType")
    elif mongo_id:
        tokens = mongo_id.args.get("targetType") or mongo_id.args.get("value")
    else:
        tokens = None
    if tokens:
        raw = text_of(tokens)
        first, dot, rest = raw.partition(".")
        imported = dict(scope.imports).get(first, first)
        resolved = imported + dot + rest
        qualifier, _, value = resolved.rpartition(".")
        if not qualifier and any(full == f"{FIELD_TYPE}.*" for _, full in scope.imports):
            qualifier = FIELD_TYPE
        if qualifier not in ("FieldType", FIELD_TYPE) or value not in BSON_TARGETS:
            return f"unresolved target {resolved}", None
        target = value
    elif name == "_id" and not (mongo_id or field) and described in {"string", "biginteger"}:
        target = "OBJECT_ID"
    if target == "OBJECT_ID" and name == "_id" and described in {"string", "biginteger"}:
        return target, f"OBJECT_ID when convertible from {described}"
    if target == "IMPLICIT":
        return target, NATIVE_BSON.get(described)
    return target, target


def jvm_main_files(src):
    return [p for p in src.main_code_files() if lang.adapter(p) is lang.jvm]


class Code:
    """Every type of one revision's main code, and how a name written in one of them resolves."""

    def __init__(self, src):
        paths = jvm_main_files(src)
        src.preload(paths)
        self.files, self.types, self.by_simple, self.limitations = {}, {}, {}, []
        for p in paths:
            try:
                self.files[p] = jvm_types.parse(p, "\n".join(src.lines(p)))
            except (IndexError, RecursionError, KeyError):
                self.limitations.append(f"`{p}` could not be parsed, so its classes are not compared.")
        for f in self.files.values():
            for d in f.types:
                self.types.setdefault(d.qualified, d)
                self.by_simple.setdefault(d.name, []).append(d)
        self.aliases = {}
        for f in self.files.values():
            for name, aliased in f.aliases.items():
                self.aliases[f"{f.package}.{name}" if f.package else name] = (aliased, f)
        self.subtypes = {}
        for d in self.types.values():
            for s in d.supertypes:
                parent = self.resolve(s.name, d)
                if parent:
                    self.subtypes.setdefault(parent.qualified, []).append(d)

    def resolve(self, name, scope):
        """The main-code type a name means inside `scope`, or None for a JDK, Kotlin or library type."""
        head, _, rest = name.partition(".")
        found = None
        outer = scope
        while outer is not None and found is None:
            found = self.types.get(f"{outer.qualified}.{head}")
            if outer.name == head:
                found = found or outer
            outer = outer.outer
        if found is None:
            imported = next((full for alias, full in scope.imports if alias == head), None)
            if imported:
                found = self.types.get(imported)
                if found is None and not rest:
                    return None
        if found is None:
            found = self.types.get(f"{scope.package}.{head}" if scope.package else head)
        if found is None:
            for _, full in scope.imports:
                if full.endswith(".*"):
                    found = found or self.types.get(f"{full[:-2]}.{head}")
        if found is None:
            return self.types.get(name)
        return self.types.get(f"{found.qualified}.{rest}") if rest else found

    def mapping_annotation(self, annotations, name, scope):
        for a in annotations:
            written, owner = a.written_name, scope
            seen = set()
            while (scope.language == "kotlin" and (key := (owner.path, written)) not in seen
                   and (target := self.alias(written, owner))):
                seen.add(key)
                aliased, file = target
                written, owner = aliased.name, self.file_scope(file)
            resolved = None if (owner.path, written) in seen else self.mapping_annotation_type(written, owner)
            if resolved is None and a.name == name:
                return a
            if resolved and resolved.startswith(f"{MONGODB_PACKAGE}.") and resolved.rsplit(".", 1)[-1] == name:
                return a
        return None

    def mapping_annotation_type(self, written, scope):
        declared = self.resolve(written, scope)
        if declared:
            return declared.qualified
        head, dot, rest = written.partition(".")
        imported = dict(scope.imports).get(head)
        if imported or dot:
            qualified = imported + dot + rest if imported else written
            return qualified if qualified in KNOWN_MAPPING_ANNOTATIONS else None
        candidate = f"{scope.package}.{written}"
        if candidate in KNOWN_MAPPING_ANNOTATIONS:
            return candidate
        candidates = {f"{full[:-2]}.{written}" for _, full in scope.imports if full.endswith(".*")}
        known = candidates & KNOWN_MAPPING_ANNOTATIONS
        return next(iter(known)) if len(known) == 1 else None

    def file_scope(self, f):
        """What names resolve against at the top level of a file."""
        return SimpleNamespace(outer=None, name="", qualified=f.package, package=f.package, imports=f.imports, path=f.path)

    def alias(self, name, scope):
        """(aliased type, declaring file) of the typealias a name means inside `scope`, or None."""
        head, dot, rest = name.partition(".")
        if dot:
            imported = dict(scope.imports).get(head, head)
            return self.aliases.get(f"{imported}.{rest}")
        f = self.files[scope.path]
        if name in f.aliases:
            return f.aliases[name], f
        imported = next((full for alias, full in scope.imports if alias == name), None)
        if imported:
            return self.aliases.get(imported)
        for package in [scope.package] + [full[:-2] for _, full in scope.imports if full.endswith(".*")]:
            found = self.aliases.get(f"{package}.{name}" if package else name)
            if found:
                return found
        return None

    def qualify(self, t, scope, bound=None, seen=()):
        """The type with typealiases expanded, type parameters replaced by `bound` and main-code names written in full, so that
        it means the same wherever it is read."""
        if bound and t.name in bound and not t.args:
            b = bound[t.name]
            return jvm_types.Type(b.name, b.args, t.nullable or b.nullable)
        found = None if t.name in seen else self.alias(t.name, scope)
        if found:
            aliased, f = found
            # The alias's own parameters stand for the arguments written where it is used
            given = [self.qualify(a, scope, bound, seen) for a in t.args]
            params = f.alias_params.get(t.name.split(".")[-1], [])
            out = self.qualify(aliased, self.file_scope(f), dict(zip(params, given)), (*seen, t.name))
            return jvm_types.Type(out.name, out.args, t.nullable or out.nullable)
        target = self.resolve(t.name, scope)
        return jvm_types.Type(target.qualified if target else t.name,
                              [self.qualify(a, scope, bound, seen) for a in t.args], t.nullable)

    def descendants(self, d):
        out, todo = [], [d]
        while todo:
            for sub in self.subtypes.get(todo.pop().qualified, []):
                if sub not in out:
                    out.append(sub)
                    todo.append(sub)
        return sorted(out, key=lambda x: x.qualified)

    def constant(self, tokens, scope):
        """The string an annotation argument means: a literal, or a constant of this or an imported type."""
        if len(tokens) == 1 and tokens[0].kind == "string":
            return jvm_types.unquote(tokens[0].text)
        if any(t.kind == "string" for t in tokens):
            return None
        ref = text_of(tokens)
        owner_name, _, name = ref.rpartition(".")
        if owner_name:
            owner = self.resolve(owner_name.removesuffix(".Companion"), scope)
            return owner.constants.get(name) if owner else None
        outer = scope
        while outer is not None:
            if name in outer.constants:
                return outer.constants[name]
            outer = outer.outer
        file = self.files[scope.path]
        if name in file.constants:
            return file.constants[name]
        imported = next((full for alias, full in scope.imports if alias == name), None)
        if imported:
            owner_full, _, member = imported.rpartition(".")
            owner = self.types.get(owner_full.removesuffix(".Companion"))
            if owner:
                return owner.constants.get(member)
            return next((f.constants[member] for f in self.files.values() if f.package == owner_full and member in f.constants), None)
        return next((f.constants[name] for f in self.files.values() if f.package == scope.package and name in f.constants), None)


def annotation(annotations, name):
    return next((a for a in annotations if a.name == name), None)


def document_of(d):
    """The class's Spring Data `@Document`, matched by exact name, and not another library's annotation of that name."""
    if "annotation" in d.modifiers:
        return None
    a = annotation(d.annotations, "Document")
    if a and any(alias == "Document" and ".mongodb." not in full for alias, full in d.imports):
        return None
    return a


def is_abstract(d):
    return d.kind == "interface" or bool({"abstract", "sealed"} & d.modifiers)


class Snapshot:
    def __init__(self, src):
        self.code = Code(src)
        self.limitations = list(self.code.limitations)
        self.fields = {}        # (collection, root, path, declaring class) to the field
        self.roots = {}         # qualified root name to its collection
        self.classes = {}       # qualified name of every stored class to its Decl
        self.behind_abstract = set()    # classes stored where the declared type is one they implement
        self.holders = {}               # such a class to the (collection, field path) places that hold its parent
        self.enums = {}         # qualified name to (Decl, set of (collection, root, path))
        self.by_name = {}       # enums converted from stored strings
        self.indexes = {}       # (collection, keys) to the index
        self.versions = {}      # (collection, class) to the field
        documents = [d for d in self.code.types.values() if document_of(d)]
        self.documents = sorted(d.qualified for d in documents)
        reached = set()
        for d in documents:
            self.reach(d, reached, set())
        for d in sorted(documents, key=lambda d: d.qualified):
            named = {"collection", "value"} & set(document_of(d).args)
            if d.qualified in reached and not named:
                continue
            collection = self.collection_of(d)
            self.roots[d.qualified] = collection
            if is_abstract(d):
                for sub in self.code.descendants(d):
                    self.walk(sub, collection, d.name, "", (d.qualified,))
                    self.behind_abstract.add(sub.qualified)
                    self.holders.setdefault(sub.qualified, set()).add((collection, d.name, ""))
            self.walk(d, collection, d.name, "", ())
        self.find_by_name()
        self.find_unread()

    def reach(self, d, reached, seen):
        """Every class stored inside `d`, whatever collection it is."""
        if d.qualified in seen:
            return
        seen.add(d.qualified)
        for owner, m in self.stored_members(d):
            if annotation(m.annotations, "DBRef") or annotation(m.annotations, "DocumentReference"):
                continue
            for t in self.leaves(m.type, owner):
                if t[1] is None:
                    continue
                target = t[1]
                targets = [target] + (self.code.descendants(target) if is_abstract(target) else [])
                for x in targets:
                    if x is not d:
                        reached.add(x.qualified)
                    self.reach(x, reached, seen)

    def leaves(self, t, scope):
        """(name, main-code type or None) of every type a declared type is made of."""
        t = self.code.qualify(t, scope)
        if t.name.split(".")[-1] not in COLLECTIONS | MAPS:
            yield t.name, self.code.resolve(t.name, scope)
        for a in t.args:
            yield from self.leaves(a, scope)

    def stored_members(self, d, args=(), seen=()):
        """[(declaring class, member)] of what is stored for `d`, inherited members included, with the type arguments in `args`
        put in place of the type parameters."""
        bound = dict(zip(d.type_params, args))
        typed = lambda m: replace(m, type=self.code.qualify(m.type, d, bound))
        out = [(d, typed(m)) for m in d.members if not m.static and not m.transient]
        names = {m.name for _, m in out}
        for s in d.supertypes:
            parent = self.code.resolve(s.name, d)
            if parent and parent.kind != "interface" and parent.qualified not in seen:
                given = [self.code.qualify(a, d, bound) for a in s.args]
                out += [(o, m) for o, m in self.stored_members(parent, given, (*seen, d.qualified)) if m.name not in names]
        return out

    def collection_of(self, d):
        a = document_of(d)
        tokens = a.args.get("collection") or a.args.get("value")
        default = d.name[:1].lower() + d.name[1:]
        if not tokens:
            return default
        name = self.code.constant(tokens, d)
        if name is None:
            self.limitations.append(f"The collection name `{text_of(tokens)}` of `{d.name}` could not be resolved.")
            return f"{{{text_of(tokens)}}}"
        return name or default

    def stored_name(self, m, owner, field, mongo_id):
        if annotation(m.annotations, "Id") or mongo_id:
            return "_id"
        if field:
            tokens = field.args.get("name") or field.args.get("value")
            if tokens:
                return self.code.constant(tokens, owner) or text_of(tokens)
        return "_id" if m.name == "id" else m.name

    def describe(self, t, scope):
        """(the type as it is compared and shown, the main-code classes it holds)."""
        t = self.code.qualify(t, scope)
        simple = t.name.split(".")[-1]
        target = self.code.resolve(t.name, scope)
        if target is None:
            if simple in COLLECTIONS:
                inner, held = self.describe(t.args[0], scope) if t.args else (simple.removesuffix("Array").lower() or "opaque", [])
                return f"list<{inner}>", held
            if simple in MAPS:
                parts = [self.describe(a, scope) for a in t.args] or [("opaque", [])]
                return f"map<{', '.join(p for p, _ in parts)}>", [h for _, held in parts for h in held]
            if simple in OPAQUE:
                return "opaque", []
            return SCALARS.get(simple, f"other:{simple}"), []
        return ("enum" if target.kind == "enum" else "object"), [(target, t.args)]

    def nullability(self, d, m, described):
        if d.language == "kotlin":
            return "nullable" if m.type.nullable else "nonnull"
        if any(a.name == "Nullable" or a.name == "CheckForNull" for a in m.annotations):
            return "nullable"
        if any(a.name in ("NonNull", "NotNull", "Nonnull") for a in m.annotations):
            return "nonnull"
        return "primitive" if m.type.name in PRIMITIVES else "unknown"

    def nullable_elements(self, t, at=()):
        """The positions of the type arguments that may hold null."""
        out = []
        for i, a in enumerate(t.args):
            out += ([(*at, i)] if a.nullable else []) + self.nullable_elements(a, (*at, i))
        return out

    def walk(self, d, collection, root, prefix, stack, args=()):
        if d.qualified in stack:
            return
        stack = (*stack, d.qualified)
        self.classes[d.qualified] = d
        if d.kind == "enum":
            return
        if d.language == "kotlin" and any(not m.transient for m in d.body_members) and d.kind != "interface":
            names = ", ".join(f"`{m.name}`" for m in d.body_members if not m.transient)
            self.limitations.append(f"`{d.name}` declares {names} outside its constructor, and those are not compared.")
        for owner, m in self.stored_members(d, args):
            field = self.code.mapping_annotation(m.annotations, "Field", owner)
            mongo_id = self.code.mapping_annotation(m.annotations, "MongoId", owner)
            name = self.stored_name(m, owner, field, mongo_id)
            path = prefix + name
            reference = annotation(m.annotations, "DBRef") or annotation(m.annotations, "DocumentReference")
            described, held = ("reference", []) if reference else self.describe(m.type, owner)
            bson_target, bson_type = bson_mapping(field, mongo_id, owner, name, described)
            self.fields[(collection, root, path, d.qualified)] = dict(
                type=described, nullability=self.nullability(owner, m, described), default=m.default, language=owner.language,
                path=owner.path, line=m.line, held=[h.qualified for h, _ in held],
                bson_target=bson_target, bson_type=bson_type,
                elements=self.nullable_elements(self.code.qualify(m.type, owner)))
            if "opaque" in described:
                self.limitations.append(f"`{d.name}.{m.name}` holds `{described}`, whose stored shape cannot be read.")
            if annotation(m.annotations, "Version") and not prefix:
                self.versions[(collection, d.qualified)] = (path, owner.path, m.line)
            self.indexed(m, collection, root, path, owner)
            for target, given in held:
                if target.kind == "enum":
                    self.enums.setdefault(target.qualified, (target, set()))[1].add((collection, root, path))
                    self.classes[target.qualified] = target
                    continue
                subtypes = self.code.descendants(target) if is_abstract(target) else []
                for sub in subtypes:
                    self.behind_abstract.add(sub.qualified)
                    self.holders.setdefault(sub.qualified, set()).add((collection, root, path))
                for x in [target] + subtypes:
                    self.walk(x, collection, root, path + ".", stack, given if x is target else ())
        if not prefix:
            self.compound_indexes(d, collection, root)

    def indexed(self, m, collection, root, path, owner):
        a = annotation(m.annotations, "Indexed")
        if a:
            self.add_index(collection, root, ((path, "1"),), a, owner.path, a.line)

    def compound_indexes(self, d, collection, root):
        found = [a for a in d.annotations if a.name == "CompoundIndex"]
        for group in (a for a in d.annotations if a.name == "CompoundIndexes"):
            tokens = group.args.get("value", [])
            for part in jvm_types.split_top([t for t in tokens if t.text not in ("[", "]", "{", "}")] if tokens else []):
                p = jvm_types.Parser(d.path, "").sub(part)
                if p.peek() == "@":
                    found.append(p.annotation())
                elif p.peek() == "CompoundIndex":
                    p.i -= 1
                    found.append(p.annotation())
        for a in found:
            definition = self.code.constant(a.args.get("def", []), d) if a.args.get("def") else None
            if definition is None:
                self.limitations.append(f"A compound index of `{d.name}` has no definition that could be read.")
                continue
            keys = tuple((k, v) for k, v in re.findall(r"""['"]?([\w.]+)['"]?\s*:\s*['"]?(-?\w+)['"]?""", definition))
            self.add_index(collection, root, keys, a, d.path, a.line)

    def add_index(self, collection, root, keys, a, path, line):
        flag = lambda name: name in a.args and text_of(a.args[name]) == "true"
        ttl = None
        for name in ("expireAfterSeconds", "expireAfter"):
            if name in a.args:
                tokens = a.args[name]
                raw = jvm_types.unquote(tokens[0].text) if tokens[0].kind == "string" else text_of(tokens)
                if raw not in ("", "-1"):
                    ttl = seconds(raw)
        name = a.args["name"][0].text.strip("\"") if "name" in a.args else None
        self.indexes[(collection, keys)] = dict(name=name, unique=flag("unique"), sparse=flag("sparse"), ttl=ttl, root=root, path=path, line=line)

    def find_by_name(self):
        """Enums that code turns stored strings into, in the files that declare or name a stored class."""
        names = {d.name for d in self.classes.values() if d.kind != "enum"}
        for path, f in self.code.files.items():
            if not any(t.kind == "word" and t.text in names for t in f.tokens):
                continue
            words = [t.text for t in f.tokens]
            for i, w in enumerate(words):
                ref = None
                if w == "valueOf" and i >= 2 and words[i - 1] == ".":
                    ref = words[i - 2]
                    if ref == "Enum" and words[i + 1:i + 2] == ["("] and i + 2 < len(words):
                        ref = words[i + 2]
                elif w == "enumValueOf" and i + 2 < len(words) and words[i + 1] == "<":
                    ref = words[i + 2]
                elif w in ("entries", "values") and i >= 2 and words[i - 1] == "." and (w == "entries" or words[i + 1:i + 2] == ["("]):
                    ref = words[i - 2]
                if ref:
                    d = self.code.resolve(ref, f.types[0] if f.types else self.code.file_scope(f))
                    if d and d.kind == "enum":
                        self.by_name[d.qualified] = d

    def find_unread(self):
        for d in self.code.types.values():
            if annotation(d.annotations, "Document") and d.kind == "companion":
                self.limitations.append(f"`{d.qualified}` carries `@Document` and is not compared.")

    def type_value(self, qualified):
        d = self.classes[qualified]
        a = annotation(d.annotations, "TypeAlias")
        if a and a.args.get("value"):
            return self.code.constant(a.args["value"], d) or text_of(a.args["value"])
        return qualified

    def shape(self, qualified):
        d = self.classes[qualified]
        return tuple(sorted(d.entries)) if d.kind == "enum" else tuple(sorted(m.name for _, m in self.stored_members(d)))


def seconds(raw):
    if raw.isdigit():
        return int(raw)
    parts = re.findall(r"(\d+)\s*([dhms])", raw.lower().removeprefix("p"))
    if parts and re.fullmatch(r"p?t?(\d+\s*[dhms]\s*t?)+", raw.lower()):
        return sum(int(n) * dict(d=86400, h=3600, m=60, s=1)[u] for n, u in parts)
    return raw


def snapshot(src):
    s = Snapshot(src)
    return dict(documents=s.documents, limitations=sorted(set(s.limitations)), collections=sorted(set(s.roots.values())),
                roots=dict(sorted(s.roots.items())))


def renames(base, head):
    """{base class: head class} for classes that moved or were renamed: the only added class with the same name, alias or members."""
    gone = [q for q in base.classes if q not in head.classes]
    new = [q for q in head.classes if q not in base.classes]
    out = {}
    tests = (lambda a, b: base.type_value(a) != a and base.type_value(a) == head.type_value(b),
             lambda a, b: base.classes[a].name == head.classes[b].name,
             lambda a, b: base.shape(a) and base.shape(a) == head.shape(b))
    for same in tests:
        for a in gone:
            if a in out:
                continue
            found = [b for b in new if b not in out.values() and base.classes[a].kind == head.classes[b].kind and same(a, b)]
            if len(found) == 1:
                out[a] = found[0]
    return out


def type_level(old, new):
    """The level of a stored type changing, or None when what is stored does not change."""
    if old == new:
        return None
    inner = lambda t: t[5:-1] if t.startswith("list<") else None
    if inner(old) is not None and inner(new) is not None:
        return type_level(inner(old), inner(new))
    known = lambda t: t in PRIMITIVES | {"string", "enum", "object"} or t.startswith("list<")
    if not known(old) or not known(new) or (old, new) == ("enum", "string"):
        return "check"
    if (old, new) in WIDENINGS:
        return "compatible"
    return "breaking"


class Compare:
    def __init__(self, base, head):
        self.base, self.head = base, head
        self.out = []
        self.renamed = renames(base, head)
        # A root that moved to another collection or class name, so its fields are compared under the head's names
        # Several modules may each hold a root of one simple name, so every old root is kept
        self.moved = []
        for old, collection in sorted(base.roots.items()):
            new = self.renamed.get(old, old)
            if new in head.roots:
                self.moved.append((collection, base.classes[old].name, head.roots[new], head.classes[new].name, old, new))

    def add(self, rule, level, subject_id, subject, reason, before=None, after=None, old=None, new=None):
        places = []
        if new:
            places.append(stored.evidence(new[0], new[1], "head"))
        if old:
            places.append(stored.evidence(old[0], old[1], "base"))
        self.out.append(stored.finding("mongo", rule, level, subject_id, subject, reason, before, after, places))

    def at(self, collection, root):
        targets = {(m[2], m[3]) for m in self.moved if (m[0], m[1]) == (collection, root)}
        return targets.pop() if len(targets) == 1 else (collection, root)

    def run(self):
        self.collections()
        self.field_rules()
        self.enum_rules()
        self.type_values()
        self.lost_subtypes()
        self.index_rules()
        return self.out

    def collections(self):
        for collection, root, now, new_root, old, new in self.moved:
            if collection != now:
                b, h = self.base.classes[old], self.head.classes[new]
                self.add("M6", "breaking", f"{collection}/{new_root}/*", f"{collection} ({new_root})",
                         "The class now maps another collection, so the documents already stored are no longer read.",
                         collection, now, (b.path, b.line), (h.path, h.line))
        mapped_before = {m[2] for m in self.moved} | set(self.base.roots.values())
        for q, collection in sorted(self.head.roots.items()):
            if collection not in mapped_before:
                d = self.head.classes[q]
                self.add("M10", "compatible", f"{collection}/{d.name}/*", f"{collection} ({d.name})",
                         "A new collection, so nothing stored has this shape yet.", new=(d.path, d.line))

    def field_rules(self):
        head = self.head
        base_fields = {}
        for (collection, root, path, declaring), f in self.base.fields.items():
            c, r = self.at(collection, root)
            base_fields[(c, r, path, self.renamed.get(declaring, declaring))] = f
        union = lambda fields: {(c, p) for c, _, p, _ in fields}
        old_paths, new_paths = union(base_fields), union(head.fields)
        head_collections, old_collections = set(head.roots.values()), {c for c, _ in old_paths}
        parent = lambda p: p.rpartition(".")[0]

        gone = set()
        for (c, r, path, declaring), f in sorted(base_fields.items()):
            if c not in head_collections:
                q = next((q for q, x in self.base.roots.items() if x == c), None)
                d = self.base.classes[q] if q else None
                self.add("M1", "check", f"{c}/{r}/*", f"{c} ({r})",
                         "No class maps this collection any more. The documents stay stored.",
                         old=(d.path, d.line) if d else (f["path"], f["line"]))
                continue
            if (c, path) in new_paths or (parent(path) and (c, parent(path)) not in new_paths) or (c, path) in gone:
                continue
            gone.add((c, path))
            self.add("M1", "breaking", f"{c}/{r}/{path}", f"{c}.{path}",
                     "No class that maps the collection holds this stored field any more, so what is stored under it is lost to the code.",
                     f["type"], old=(f["path"], f["line"]))

        for key, f in sorted(head.fields.items()):
            c, r, path, declaring = key
            if c not in old_collections or (parent(path) and (c, parent(path)) not in old_paths):
                continue
            ident, subject = f"{c}/{r}/{path}", f"{c}.{path}"
            before = base_fields.get(key) or next((x for k, x in sorted(base_fields.items())
                                                   if (k[0], k[2], k[3]) == (c, path, declaring)), None)
            where = (f["path"], f["line"])
            if before is None:
                is_new_subtype = declaring not in {k[3] for k in base_fields} and declaring not in head.roots \
                    and (c, path) in old_paths
                if is_new_subtype or (declaring in head.behind_abstract and declaring not in self.base.classes
                                      and declaring not in self.renamed.values()):
                    continue
                self.added(ident, subject, f, where)
                continue
            old_where = (before["path"], before["line"])
            if f["language"] == "kotlin" == before["language"]:
                if set(before["elements"]) - set(f["elements"]) and before["type"] == f["type"]:
                    self.add("M3", "breaking", ident, subject, "An element may no longer be null, and stored documents may hold one.",
                             "nullable element", "nonnull element", old_where, where)
                if before["default"] and not f["default"] and f["nullability"] == "nonnull" == before["nullability"]:
                    self.add("M2", "check", ident, subject,
                             "The default is gone. A document stored without the field no longer loads.",
                             "default", "no default", old_where, where)
            level = type_level(before["type"], f["type"])
            old_bson, new_bson = before["bson_type"], f["bson_type"]
            if before["bson_target"] != f["bson_target"] and (None in (old_bson, new_bson) or old_bson != new_bson):
                if None in (old_bson, new_bson):
                    self.add("M4", "breaking" if level == "breaking" else "check", ident, subject,
                             "The BSON conversion changed and the stored type could not be resolved.",
                             old_bson or before["bson_target"], new_bson or f["bson_target"], old_where, where)
                else:
                    bson_level = "check" if {old_bson, new_bson} <= BSON_NUMERIC and level != "breaking" else "breaking"
                    self.add("M4", bson_level, ident, subject,
                             "The BSON conversion changed. Queries may no longer match stored values.",
                             old_bson, new_bson, old_where, where)
            elif level:
                self.add("M4", level, ident, subject, "The stored type changed.", before["type"], f["type"], old_where, where)
            was, now = before["nullability"], f["nullability"]
            if was != now:
                if now == "nullable" or (was == "primitive" and now == "unknown"):
                    self.add("M10", "compatible", ident, subject, "The field may now be absent or null.", was, now, old_where, where)
                elif now == "nonnull" and was == "nullable":
                    self.add("M3", "breaking", ident, subject, "A document that holds null, or lacks the field, no longer loads.",
                             was, now, old_where, where)
                elif not (was == "nonnull" and now == "primitive"):
                    self.add("M3", "check", ident, subject, "The code does not say whether the field may be null.", was, now,
                             old_where, where)

    def added(self, ident, subject, f, where):
        if f["nullability"] == "nullable" or (f["default"] and f["language"] == "kotlin"):
            self.add("M10", "compatible", ident, subject, "A new field that stored documents may lack.", after=f["type"], new=where)
        elif f["nullability"] == "nonnull":
            self.add("M2", "breaking", ident, subject,
                     "A new field that is not nullable and has no default. Documents stored before it lack the field.",
                     after=f["type"], new=where)
        elif f["default"]:
            self.add("M2", "check", ident, subject,
                     "A new field with an initializer. A constructor that Spring Data calls may still pass null for a stored document "
                     "that lacks it.", after=f["type"], new=where)
        else:
            self.add("M2", "check", ident, subject,
                     "A new field, and the code does not say whether it may be null. Documents stored before it lack the field.",
                     after=f["type"], new=where)

    def enum_rules(self):
        reported = set()
        new_fields = {}
        for (c, r, path, _), f in self.head.fields.items():
            new_fields.setdefault((c, path), set()).update(f["held"])
        for q, (d, places) in sorted(self.base.enums.items()):
            for collection, root, path in sorted(places):
                c, r = self.at(collection, root)
                now = [self.head.classes[h] for h in new_fields.get((c, path), ()) if h in self.head.classes
                       and self.head.classes[h].kind == "enum"]
                if not now:
                    continue
                kept = {name for e in now for name in e.entries}
                for name, line in sorted(d.entries.items()):
                    if name not in kept:
                        reported.add((q, name))
                        self.add("M5", "breaking", f"{c}/{r}/{path}.{name}", f"{c}.{path} = {name}",
                                 f"The constant `{name}` of `{d.name}` is gone, and a document that stores it no longer loads.",
                                 name, old=(d.path, line), new=(now[0].path, now[0].line))
        for q, d in sorted({**self.base.by_name, **{q: self.base.code.types[q] for q in self.head.by_name
                                                    if q in self.base.code.types}}.items()):
            new = self.head.code.types.get(self.renamed.get(q, q))
            for name, line in sorted(d.entries.items()):
                if (q, name) in reported or (new and name in new.entries):
                    continue
                self.add("M5", "check", f"enum/{d.name}/{name}", f"{d.name}.{name}",
                         f"Code turns stored strings into `{d.name}`, and `{name}` is gone from it.",
                         name, old=(d.path, line), new=(new.path, new.line) if new else None)

    def type_values(self):
        behind = self.head.behind_abstract | {self.renamed.get(q, q) for q in self.base.behind_abstract}
        for old, d in sorted(self.base.classes.items()):
            new = self.renamed.get(old, old)
            if d.kind == "enum" or is_abstract(d) or new not in self.head.classes:
                continue
            was, now = self.base.type_value(old), self.head.type_value(new)
            if was == now:
                continue
            h = self.head.classes[new]
            places = sorted({(c, r) for c, r, _, q in self.head.fields if q == new})
            collection = self.head.roots.get(new) or (places[0][0] if places else "-")
            named = d.name if d.name == h.name else f"{d.name}, now {h.name}"
            self.add("M7", "breaking" if new in behind else "check", f"{collection}/{h.name}/_class", f"{collection} _class of {named}",
                     "The type name stored in `_class` changed, so a stored value no longer names this class.",
                     was, now, (d.path, d.line), (h.path, h.line))

    def lost_subtypes(self):
        """A subtype that is gone while its parent is still stored leaves `_class` values that name no class."""
        kept = {self.head.type_value(q) for q in self.head.classes}
        collections = set(self.head.roots.values())
        held = {(c, p) for c, _, p, _ in self.head.fields}
        for q in sorted(self.base.behind_abstract):
            d = self.base.classes.get(q)
            if not d or d.kind == "enum" or is_abstract(d) or self.renamed.get(q, q) in self.head.classes:
                continue
            was = self.base.type_value(q)
            places = sorted((self.at(c, r)[0], p) for c, r, p in self.base.holders.get(q, ()))
            alive = [c for c, p in places if c in collections and (not p or (c, p) in held)]
            if was in kept or not alive:
                continue
            collection = alive[0]
            self.add("M7", "breaking", f"{collection}/{d.name}/_class", f"{collection} _class of {d.name}",
                     "The subtype is gone, so a stored `_class` value names no class.", was, old=(d.path, d.line))

    def index_rules(self):
        old = {}
        for (collection, keys), index in self.base.indexes.items():
            old[(self.at(collection, index["root"])[0], keys)] = index
        existing = {self.at(c, self.base.classes[q].name)[0] for q, c in self.base.roots.items()}
        show = lambda keys: ", ".join(f"{k}: {v}" for k, v in keys)
        for (c, keys), index in sorted(self.head.indexes.items()):
            if c not in existing:
                continue
            was = old.get((c, keys))
            ident, subject = f"{c}/{index['root']}/index({show(keys)})", f"{c} index {index['name']} on {show(keys)}" if index["name"] else f"{c} index on {show(keys)}"
            where = (index["path"], index["line"])
            before = (was["path"], was["line"]) if was else None
            if index["unique"] and not (was and was["unique"]):
                self.add("M8", "breaking", ident, subject,
                         "A new unique index fails to build, or rejects writes, where stored documents repeat a value.",
                         after="unique", old=before, new=where)
            ttl, previous = index["ttl"], was["ttl"] if was else None
            if ttl is not None and ttl != previous:
                if previous is None or (isinstance(ttl, int) and isinstance(previous, int) and ttl < previous):
                    self.add("M8", "breaking", ident, subject, "The database now deletes documents sooner.",
                             None if previous is None else f"{previous} s", f"{ttl} s" if isinstance(ttl, int) else ttl, before, where)
                elif not (isinstance(ttl, int) and isinstance(previous, int)):
                    self.add("M8", "check", ident, subject, "The time to live changed and cannot be compared.",
                             str(previous), str(ttl), before, where)
        for (c, keys), index in sorted(old.items()):
            if (c, keys) not in self.head.indexes and c in set(self.head.roots.values()):
                self.add("M9", "check", f"{c}/{index['root']}/index({show(keys)})", f"{c} index on {show(keys)}",
                         "The index is no longer declared. Queries that relied on it may slow down.",
                         show(keys), old=(index["path"], index["line"]))
        versions = {(self.at(c, self.base.classes[q].name)[0] if q in self.base.roots else c, self.renamed.get(q, q)): v
                    for (c, q), v in self.base.versions.items()}
        for key in sorted(set(versions) ^ set(self.head.versions)):
            collection, q = key
            added = key in self.head.versions
            if collection not in existing or (added and q not in self.base.classes and q not in self.renamed.values()):
                continue
            path, file, line = self.head.versions[key] if added else versions[key]
            d = self.head.classes.get(q) or self.base.classes[q]
            self.add("M9", "check", f"{collection}/{d.name}/{path}", f"{collection}.{path} @Version",
                     "`@Version` was added, and stored documents have no version." if added
                     else "`@Version` was removed, so concurrent writes are no longer rejected.",
                     new=(file, line) if added else None, old=None if added else (file, line))


def not_checked(src):
    out = []
    main = set(jvm_main_files(src))
    for status, path in src.changed():
        if status == "D" or path not in main:
            continue
        text = "\n".join(src.lines(path))
        if INDEX_CALL.search(text):
            out.append(dict(path=path, reason="creates or changes indexes in code"))
        if RAW_DOCUMENT.search(text):
            out.append(dict(path=path, reason="writes `org.bson.Document` directly"))
    return out


def extract(src):
    base_src = src.base_source()
    if not (applies(src) or (base_src and applies(base_src))):
        return None
    head = Snapshot(src)
    limitations, findings = list(head.limitations), []
    if base_src:
        base = Snapshot(base_src)
        limitations += base.limitations
        findings = Compare(base, head).run()
    if head.roots:
        limitations.append(OTHER_READERS)
    return dict(name="mongo", config={}, limitations=limitations, not_checked=not_checked(src), findings=findings)
