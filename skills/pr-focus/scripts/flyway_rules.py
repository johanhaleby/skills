"""The rules a migration's operations are judged by, written once for every dialect, and the replay that says what the
database held before them. Each rule reads one operation kind."""
ALIASES = {"integer": "int", "int4": "int", "int8": "bigint", "int2": "smallint", "bool": "boolean",
           "character varying": "varchar", "character": "char", "numeric": "decimal", "float8": "double",
           "double precision": "double", "float4": "float", "real": "float", "serial": "int", "bigserial": "bigint",
           "smallserial": "smallint", "timestamp without time zone": "timestamp",
           "timestamp with time zone": "timestamptz"}
SERIAL = {"serial", "bigserial", "smallserial"}
# Each family runs from the narrowest to the widest, so a move down it can lose data
FAMILIES = (("float", "double"),
            ("char", "varchar", "tinytext", "text", "mediumtext", "longtext"),
            ("tinyblob", "blob", "mediumblob", "longblob"))


INTEGER_BITS = {"tinyint": 8, "smallint": 16, "mediumint": 24, "int": 32, "bigint": 64}
# Bytes a type holds at most, and what MySQL gives a type written without a size
CAPACITY = {"tinytext": 255, "text": 65535, "mediumtext": 16777215, "tinyblob": 255, "blob": 65535, "mediumblob": 16777215}
MYSQL_SIZES = {"decimal": dict(precision=10, scale=0), "char": dict(length=1), "datetime": dict(precision=0, length=0),
               "timestamp": dict(precision=0, length=0), "time": dict(precision=0, length=0)}


def sized(col):
    """The column with the size MySQL implies where none is written."""
    kind = ALIASES.get(col.get("type"), col.get("type"))
    if col.get("length") is None and col.get("precision") is None:
        return dict(col, **MYSQL_SIZES.get(kind, {}))
    return col


def integer_range(col, kind, mysql):
    if mysql and col.get("type") == "serial":
        return 0, (1 << 64) - 1
    bits = INTEGER_BITS.get(kind)
    if bits is None:
        return None
    if col.get("unsigned") or col.get("zerofill"):
        return 0, (1 << bits) - 1
    half = 1 << (bits - 1)
    return -half, half - 1


def type_change(old, new, implicit_sizes=False):
    """"narrower", "unknown" or None, for the same or a wider type."""
    a, b = ALIASES.get(old.get("type"), old.get("type")), ALIASES.get(new.get("type"), new.get("type"))
    old_range, new_range = integer_range(old, a, implicit_sizes), integer_range(new, b, implicit_sizes)
    if old_range and new_range:
        return "narrower" if new_range[0] > old_range[0] or new_range[1] < old_range[1] else None
    if any(old.get(k) != new.get(k) for k in ("unsigned", "zerofill")):
        return "unknown"
    if a != b:
        family = next((f for f in FAMILIES if a in f and b in f), None)
        if not family:
            return "unknown"
        if family.index(b) < family.index(a):
            return "narrower"
    if implicit_sizes:
        old, new = sized(old), sized(new)
    if b in CAPACITY and a in ("char", "varchar") and (old.get("length") or 0) > CAPACITY[b]:
        return "narrower"
    if old.get("length") is not None and new.get("length") is not None and new["length"] < old["length"]:
        return "narrower"
    if b in ("char", "varchar") and old.get("length") is None and a not in ("char", "varchar"):
        return "narrower"
    if old.get("precision") is not None and new.get("precision") is not None:
        scale, new_scale = old.get("scale") or 0, new.get("scale") or 0
        if new_scale < scale or new["precision"] - new_scale < old["precision"] - scale:
            return "narrower"
    return None


def shown(col):
    if not col or not col.get("type"):
        return None
    size = col.get("length") if col.get("length") is not None else col.get("precision")
    if size is not None and col.get("scale") is not None:
        size = f"{size},{col['scale']}"
    parts = [col["type"] + (f"({size})" if size is not None else "")]
    parts.extend(k for k in ("unsigned", "zerofill") if col.get(k))
    if col.get("nullable") is False:
        parts.append("not null")
    if col.get("default") is not None:
        parts.append(f"default {col['default']}")
    if col.get("auto_increment"):
        parts.append("auto_increment")
    return " ".join(parts)


def complete(col):
    """A column as a new definition leaves it: what is not written has its reset value."""
    out = dict(col)
    out.setdefault("nullable", True)
    out.setdefault("default", None)
    out["auto_increment"] = bool(col.get("auto_increment")) or col.get("type") in SERIAL
    if col.get("type") in SERIAL:
        out["nullable"] = False
    return out


def after_change(old, change):
    """The column an `alter_column` leaves behind."""
    new = change["definition"]
    if change["replaces"]:
        return complete(new)
    out = dict(old)
    if "type" in new:
        for key in ("length", "precision", "scale", "unsigned", "zerofill"):
            out.pop(key, None)
    out.update(new)
    return out


SCHEMA_CHANGES = {"drop_table", "drop_column", "rename_table", "rename_column", "add_column", "alter_column", "add_index",
                  "add_constraint"}


class Table:
    def __init__(self, existing, followed=True):
        self.existing = existing        # in the database before this change
        self.followed = followed        # whether every statement that shaped it was read
        self.columns = {}               # name to (col_def or None, existing)


class Database:
    def __init__(self):
        self.tables = {}
        self.partial = False    # whether something ran that may have shaped any table

    def apply(self, o, existing=False):
        """One operation's effect on what the tables hold."""
        kind, name = o["op"], o["table"]
        table = self.tables.get(name)
        if kind == "other" and name is None:
            self.partial = True
        if kind == "other" and o.get("creates") and not table:
            self.tables[name] = Table(existing, followed=False)
            return
        if kind == "create_table" and o.get("if_not_exists") and table:
            return
        if kind == "create_table":
            table = self.tables[name] = Table(existing)
            for column, col in o["columns"].items():
                table.columns[column] = (complete(col), existing)
            for c in o["constraints"]:
                if c["kind"] == "primary":
                    for column in c["columns"]:
                        if column in table.columns:
                            table.columns[column][0]["nullable"] = False
        elif kind == "drop_table":
            self.tables.pop(name, None)
        elif name is None:
            return
        elif kind == "rename_table":
            self.tables[o["new"]] = self.tables.pop(name, None) or Table(existing, followed=False)
        else:
            if table is None:
                if kind in ("insert", "update", "delete"):
                    return
                table = self.tables[name] = Table(True, followed=False)
            if kind == "add_column":
                table.columns[o["column"]] = (complete(o["definition"]), existing)
            elif kind == "drop_column":
                table.columns.pop(o["column"], None)
            elif kind == "rename_column":
                table.columns[o["new"]] = table.columns.pop(o["column"], (None, True))
            elif kind == "alter_column":
                col, was = table.columns.get(o["column"], (None, True))
                table.columns[o["column"]] = (after_change(col, o) if col else None, was)
            elif kind == "other":
                table.followed = False


class Judge:
    """Judges the operations of one new migration against `db`, which it advances. `report` takes the finding."""

    def __init__(self, db, capabilities, init_sql, report):
        self.db, self.capabilities, self.init_sql, self.report = db, capabilities, init_sql, report
        self.gone = set()       # names this change dropped or renamed away

    def existing(self, name):
        table = self.db.tables.get(name)
        return table if table and table.existing else None

    def column(self, table, name):
        """(col_def or None) of a column that was there before this change, or False."""
        if name in table.columns:
            col, existing = table.columns[name]
            return col if existing else False
        return None if not table.followed or self.db.partial else False

    def run(self, operations):
        for o in operations:
            self.judge(o)
            self.db.apply(o)

    def unseen(self, o):
        """A table the replay never saw may predate the migrations, so a change to its schema is judged as to an unfollowed
        one."""
        kind, name = o["op"], o["table"]
        if name is None or name in self.db.tables or name in self.gone or kind not in SCHEMA_CHANGES:
            return
        if not (kind == "drop_table" and o["if_exists"]):
            self.db.tables[name] = Table(True, followed=False)

    def judge(self, o):
        self.unseen(o)
        kind, name = o["op"], o["table"]
        if kind in ("drop_table", "rename_table"):
            self.gone.add(name)
        table = self.existing(name)
        say = lambda rule, level, what, reason, before=None, after=None: self.report(
            rule, level, what, reason, before, after, o["line"])
        sure = "breaking" if table is None or table.followed else "check"
        unsure = "" if sure == "breaking" else " The table's history could not be followed."
        if table and kind in ("drop_column", "rename_column") and table.followed and self.column(table, o["column"]) is None:
            sure, unsure = "check", " The column is not in the SQL that was read."
        if kind == "drop_table" and table:
            say("F5", sure, name, "The table is dropped with its rows, and code that reads it fails." + unsure)
        elif kind == "drop_column" and table and self.column(table, o["column"]) is not False:
            say("F5", sure, f"{name}.{o['column']}", "The column is dropped with what it holds, and code that reads it fails." + unsure,
                before=shown(self.column(table, o["column"])))
        elif kind == "rename_table" and table:
            say("F6", sure, name, "Code that still runs against the old name fails." + unsure, name, o["new"])
        elif kind == "rename_column" and table and self.column(table, o["column"]) is not False:
            say("F6", sure, f"{name}.{o['column']}", "Code that still runs against the old name fails." + unsure,
                o["column"], o["new"])
        elif kind == "add_column" and table:
            col = complete(o["definition"])
            if col["nullable"] is False and col["default"] is None and not col["auto_increment"] and not col.get("generated"):
                say("F7", sure, f"{name}.{o['column']}",
                    "A required column with no default. The statement fails where the table holds rows, and so do inserts that "
                    "leave it out." + unsure, after=shown(col))
        elif kind == "alter_column" and table:
            self.altered(o, table, say)
        elif kind == "add_index" and table:
            columns = ", ".join(o["columns"])
            if o["unique"]:
                say("F10", "breaking", f"{name} unique index ({columns})",
                    "The index fails to build, or rejects writes, where rows repeat a value.", after="unique")
            elif not o["concurrent"] and self.capabilities["concurrent_index"]:
                say("F12", "check", f"{name} index ({columns})", "Building the index without `CONCURRENTLY` blocks writes.")
        elif kind == "add_constraint" and table:
            columns = ", ".join(o["columns"])
            if o["kind"] in ("unique", "primary"):
                say("F10", "breaking", f"{name} {o['kind']} ({columns})",
                    "The statement fails, or later writes are rejected, where rows repeat a value.", after=o["kind"])
            elif o["kind"] == "foreign":
                locks = f" The wait for locks follows `{self.init_sql}`." if self.init_sql and "lock" in self.init_sql else ""
                say("F11", "check", f"{name} foreign key ({columns})",
                    "The statement fails where rows point at nothing, and it locks both tables." + locks)
            elif o["kind"] == "check":
                say("F11", "check", f"{name} check {o.get('name') or 'constraint'}",
                    "The statement fails where stored rows do not pass, and later writes that do not pass are rejected.")
        elif kind in ("update", "delete") and not o["has_where"] and (table or name not in self.db.tables):
            say("F13", "check", name, f"`{kind.upper()}` without `WHERE` changes every row.")
        elif kind == "drop_index" and (table or name not in self.db.tables):
            say("F14", "check", f"{name + ' ' if name else ''}index {o['name']}",
                "Queries that relied on the index may slow down.")
        elif kind == "drop_constraint" and (table or name not in self.db.tables):
            say("F14", "check", f"{name} {o['kind'] or 'constraint'} {o['name'] or ''}".strip(),
                "What the constraint guaranteed no longer holds.")
        elif kind == "other":
            say("F15", "check", f"{name}: {o['first_line']}" if name else o["first_line"],
                f"This statement is not read: `{o['first_line'].replace('`', '')}`")

    def altered(self, o, table, say):
        what = f"{o['table']}.{o['column']}"
        old = self.column(table, o["column"])
        if old is False:
            return
        using = o.get("using", "").replace("`", "")
        replacement = (f"`USING` replaces the stored value in every row with `{using}`."
                       if o.get("using_value") == "constant" else None)
        if old is None:
            reason = "The column's definition before this change is not known."
            if using:
                reason += f" `USING` evaluates `{using}` for every row."
            say("F8", "breaking" if replacement else "check", what, replacement or reason, after=shown(o["definition"]))
            return
        new = after_change(old, o)
        change = type_change(old, new, self.capabilities["implicit_sizes"]) if "type" in o["definition"] else None
        lost = []
        if change == "narrower":
            lost.append("The new type excludes values the old type could hold, so stored values may not fit.")
        if replacement:
            lost.append(replacement)
        if old.get("nullable") is not False and new.get("nullable") is False:
            lost.append("The column becomes required, so rows holding null and writes of null fail.")
        if old.get("default") is not None and new.get("default") is None and new.get("nullable") is False:
            lost.append("The default is gone from a required column, so inserts that leave it out fail.")
        if old.get("auto_increment") and not new.get("auto_increment"):
            lost.append("`AUTO_INCREMENT` is gone, so inserts that leave the column out fail.")
        level = "breaking" if replacement or table.followed else "check"
        if lost:
            say("F8", level, what, " ".join(lost), shown(old), shown(new))
        odd = []
        if change == "unknown":
            odd.append("The type changes in a way whose effect on stored values is not known.")
        if o.get("using_value") == "unknown":
            odd.append(f"`USING` evaluates `{using}` for every row, and it could change stored values.")
        if new.get("auto_increment") and not old.get("auto_increment"):
            odd.append("The column starts to number itself.")
        if any(old.get(k) != new.get(k) for k in ("charset", "collation") if o["replaces"] or k in o["definition"]):
            odd.append("The character set or collation changes, which can change how values compare.")
        if odd:
            say("F9", "check", what, " ".join(odd), shown(old), shown(new))
