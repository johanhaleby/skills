"""What SQL of one database looks like, and how a migration's statements become the operations the Flyway rules read.

A dialect is a profile, which is data. `parse` is the only reader of it, so a new database costs one profile and no new rule.
A statement a profile cannot read becomes `other`."""
import re

# detect: build-file artifacts, JDBC URL prefixes and SQL tells. lexical: comment, quote and block forms. forms: the statement
# forms only this dialect has. capabilities: what the rules may ask about.
PROFILES = {
    "mysql": dict(
        detect=dict(artifacts=("mysql-connector", "flyway-mysql", "mariadb-java-client"), urls=("jdbc:mysql:", "jdbc:mariadb:"),
                    tells=(r"`\w", r"\bENGINE\s*=", r"\bAUTO_INCREMENT\b")),
        lexical=dict(line_comments=("--", "#"), strings=("'", '"'), identifiers=("`",), delimiter=True, dollar=False,
                     version_comment=True, backslash=True),
        forms={"modify", "change", "table_options", "index_clauses", "drop_foreign_key", "drop_primary_key", "rename_table_statement"},
        capabilities=dict(concurrent_index=False, implicit_sizes=True)),
    "postgresql": dict(
        detect=dict(artifacts=("org.postgresql", "<artifactId>postgresql</artifactId>", "flyway-database-postgresql"),
                    urls=("jdbc:postgresql:",),
                    tells=(r"\$\w*\$", r"\b(BIG)?SERIAL\b", r"\bCONCURRENTLY\b", r"::\w", r"\bTIMESTAMPTZ\b")),
        lexical=dict(line_comments=("--",), strings=("'",), identifiers=('"',), delimiter=False, dollar=True,
                     version_comment=False, backslash=False),
        forms={"alter_type", "concurrently"},
        capabilities=dict(concurrent_index=True, implicit_sizes=False)),
    "generic": dict(
        detect=dict(artifacts=(), urls=(), tells=()),
        lexical=dict(line_comments=("--",), strings=("'",), identifiers=('"',), delimiter=False, dollar=False,
                     version_comment=False, backslash=False),
        forms=set(),
        capabilities=dict(concurrent_index=False, implicit_sizes=False)),
}

WORD = re.compile(r"[A-Za-z_\u0080-￿][\w$\u0080-￿]*|\d+(\.\d+)?")
DOLLAR = re.compile(r"\$\w*\$")
DELIMITER = re.compile(r"[ \t]*DELIMITER(?![\w$])[ \t]*(\S+)[^\n]*", re.I)


class Tok:
    __slots__ = ("kind", "text", "start", "end", "line")

    def __init__(self, kind, text, start, end, line):
        self.kind, self.text, self.start, self.end, self.line = kind, text, start, end, line

    @property
    def upper(self):
        return self.text.upper() if self.kind == "word" else ""


def statements(sql, profile):
    """[tokens] of each statement."""
    lex = PROFILES[profile]["lexical"]
    out, cur, i, line, delimiter, n = [], [], 0, 1, ";", len(sql)

    def end_statement():
        nonlocal cur
        if cur:
            out.append(cur)
        cur = []

    def add(kind, text, start, end):
        cur.append(Tok(kind, text, start, end, line))

    while i < n:
        ch = sql[i]
        if lex["delimiter"] and not cur and not sql[sql.rfind("\n", 0, i) + 1:i].strip():
            m = DELIMITER.match(sql, i)
            if m:
                delimiter, i = m.group(1), m.end()
                continue
        if ch == "\n":
            line += 1
            i += 1
        elif ch.isspace():
            i += 1
        elif sql.startswith(delimiter, i):
            end_statement()
            i += len(delimiter)
        elif any(sql.startswith(c, i) for c in lex["line_comments"]):
            j = sql.find("\n", i)
            i = n if j < 0 else j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                add("open", sql[i:], i, n)
            j = n if j < 0 else j + 2
            if lex["version_comment"] and sql.startswith("/*!", i):
                add("block", sql[i:j], i, j)
            line += sql.count("\n", i, j)
            i = j
        elif lex["dollar"] and (m := DOLLAR.match(sql, i)):
            j = sql.find(m.group(), m.end())
            add("open" if j < 0 else "block", sql[i:n if j < 0 else j + len(m.group())], i, n if j < 0 else j + len(m.group()))
            j = n if j < 0 else j + len(m.group())
            line += sql.count("\n", i, j)
            i = j
        elif ch in lex["strings"] or ch in lex["identifiers"] or (lex["dollar"] and sql[i:i + 2] in ("E'", "e'")):
            start = i
            escapes = lex["backslash"]
            if ch in "Ee" and sql[i + 1:i + 2] == "'":       # PostgreSQL's E'...' strings read backslashes
                ch, escapes, i = "'", True, i + 1
            j = i + 1
            while j < n:
                if escapes and sql[j] == "\\" and ch in lex["strings"]:
                    j += 2
                elif sql[j] == ch:
                    if sql[j + 1:j + 2] == ch:
                        j += 2
                    else:
                        break
                else:
                    j += 1
            kind = "open" if j >= n else "string" if ch in lex["strings"] else "ident"
            add(kind, sql[i + 1:j] if kind == "ident" else sql[start:j + 1], start, j + 1)
            line += sql.count("\n", i, j + 1)
            i = j + 1
        elif m := WORD.match(sql, i):
            add("word", m.group(), i, m.end())
            i = m.end()
        else:
            add("punct", ch, i, i + 1)
            i += 1
    end_statement()
    return out


def split_commas(tokens):
    parts, cur, depth = [], [], 0
    for t in tokens:
        if t.text == "(":
            depth += 1
        elif t.text == ")":
            depth -= 1
        if t.text == "," and not depth:
            parts.append(cur)
            cur = []
        else:
            cur.append(t)
    return parts + [cur] if cur else parts


class Unreadable(Exception):
    pass


class Cursor:
    def __init__(self, tokens, sql, profile):
        self.t, self.i, self.sql, self.profile = tokens, 0, sql, profile
        self.forms = PROFILES[profile]["forms"]

    def peek(self, k=0):
        return self.t[self.i + k].upper or self.t[self.i + k].text if self.i + k < len(self.t) else ""

    def take(self, *words):
        """Moves past the words when they come next."""
        if all(self.peek(k) == w for k, w in enumerate(words)):
            self.i += len(words)
            return True
        return False

    def expect(self, *words):
        if not self.take(*words):
            raise Unreadable

    def done(self):
        return self.i >= len(self.t)

    def name(self):
        """A table, column or index name without its schema and quotes, lower-cased."""
        if self.done() or self.t[self.i].kind not in ("word", "ident"):
            raise Unreadable
        name = self.t[self.i].text
        self.i += 1
        while self.take("."):
            name = self.name()
        return name.lower()

    def group(self):
        """The tokens inside the brackets that come next."""
        if self.peek() != "(":
            raise Unreadable
        depth, start = 0, self.i + 1
        while self.i < len(self.t):
            depth += {"(": 1, ")": -1}.get(self.t[self.i].text, 0)
            self.i += 1
            if not depth:
                return self.t[start:self.i - 1]
        raise Unreadable

    def columns(self):
        """The column names of a bracketed list, an expression kept as written."""
        out = []
        for part in split_commas(self.group()):
            if len(part) > 1 and part[1].text == "(" and not (len(part) > 2 and part[2].text.isdigit()):
                out.append(self.sql[part[0].start:part[-1].end].lower())
            else:
                out.append(part[0].text.lower())
        return out

    def written(self, start):
        return self.sql[self.t[start].start:self.t[self.i - 1].end] if self.i > start else ""


SIZED = {"varchar", "char", "character", "varbinary", "binary", "bit", "character varying", "nvarchar", "nchar"}
TYPE_TAILS = (("VARYING",), ("PRECISION",), ("WITH", "TIME", "ZONE"), ("WITHOUT", "TIME", "ZONE"), ("UNSIGNED",), ("ZEROFILL",))
ATTRIBUTES = {"NOT", "NULL", "DEFAULT", "AUTO_INCREMENT", "CHARACTER", "CHARSET", "COLLATE", "UNIQUE", "PRIMARY", "REFERENCES",
              "COMMENT", "AFTER", "FIRST", "CHECK", "CONSTRAINT", "GENERATED", "ON", "KEY"}


def column_type(c, out):
    if c.done() or c.t[c.i].kind not in ("word", "ident"):
        raise Unreadable
    words = [c.t[c.i].text.lower()]
    c.i += 1

    def tails():
        again = True
        while again:
            again = False
            for tail in TYPE_TAILS:
                if c.take(*tail):
                    if c.profile == "mysql" and tail[0] in ("UNSIGNED", "ZEROFILL"):
                        out[tail[0].lower()] = True
                    else:
                        words.append(" ".join(tail).lower())
                    again = True
    tails()
    args = []
    if c.peek() == "(":
        args = [p[0].text for p in split_commas(c.group()) if p]
    tails()
    while c.peek() == "[":
        c.i += 2
        words[-1] += "[]"
    out["type"] = " ".join(words)
    if args and all(a.isdigit() for a in args):
        if out["type"] in SIZED:
            out["length"] = int(args[0])
        else:
            out["precision"] = int(args[0])
            if len(args) > 1:
                out["scale"] = int(args[1])
    elif args:
        out["type"] += f"({','.join(args)})"


def definition(c):
    """(col_def, [constraint kinds written inline]) of a column from its type on. Only what is written is in the dict."""
    out, inline = {}, []
    column_type(c, out)
    while not c.done():
        if c.take("NOT", "NULL"):
            out["nullable"] = False
        elif c.take("NULL"):
            out["nullable"] = True
        elif c.take("DEFAULT"):
            start = c.i
            if c.peek() == "(":
                c.group()
            else:
                c.i += 1
                while not c.done() and c.peek() not in ATTRIBUTES:
                    if c.peek() == "(":
                        c.group()
                    else:
                        c.i += 1
            out["default"] = c.written(start)
        elif c.take("AUTO_INCREMENT"):
            out["auto_increment"] = True
        elif c.take("CHARACTER", "SET") or c.take("CHARSET"):
            out["charset"] = c.name()
        elif c.take("COLLATE"):
            out["collation"] = c.name()
        elif c.take("UNIQUE"):
            c.take("KEY")
            inline.append("unique")
        elif c.take("PRIMARY", "KEY") or c.take("KEY"):
            inline.append("primary")
        elif c.take("REFERENCES"):
            inline.append("foreign")
            c.name()
            if c.peek() == "(":
                c.group()
            while c.take("ON"):
                c.i += 1
                c.take("SET") or c.take("NO")
                c.i += 1
        elif c.take("GENERATED"):
            while not c.done() and not c.take("IDENTITY"):
                if c.peek() == "(":
                    out["generated"] = True
                    c.group()
                else:
                    c.i += 1
            if "generated" not in out:
                out["auto_increment"] = True
            if c.peek() == "(":
                c.group()
        elif c.take("COMMENT"):
            c.i += 1
        elif c.take("AFTER"):
            c.name()
        elif c.take("FIRST"):
            pass
        elif c.take("CHECK"):
            c.group()
            inline.append("check")
        elif c.take("CONSTRAINT"):
            c.name()
        elif c.take("ON", "UPDATE"):
            c.i += 1
            if c.peek() == "(":
                c.group()
        else:
            raise Unreadable
    return out, inline


def table_constraint(c):
    """(kind, columns, name) of a constraint clause, or None when a column definition comes next. `kind` is "index" for a plain
    index written inside the table."""
    index_words = "index_clauses" in c.forms
    name = None
    if c.take("CONSTRAINT"):
        if c.peek() not in ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK"):
            name = c.name()
    if c.take("PRIMARY", "KEY"):
        return "primary", c.columns(), name
    if c.take("FOREIGN", "KEY"):
        if c.peek() != "(":
            name = c.name()
        columns = c.columns()
        c.i = len(c.t)
        return "foreign", columns, name
    if c.take("CHECK"):
        c.i = len(c.t)
        return "check", [], name
    if c.take("UNIQUE"):
        keyword = index_words and (c.take("KEY") or c.take("INDEX"))
        if c.peek() != "(":
            name = c.name()
        return ("unique_index" if keyword else "unique"), c.columns(), name
    if index_words and c.peek() in ("FULLTEXT", "SPATIAL"):
        c.i += 1
        c.take("KEY") or c.take("INDEX")
        if c.peek() != "(":
            name = c.name()
        columns = c.columns()
        c.i = len(c.t)      # a parser or comment option
        return "index", columns, name
    if index_words and c.peek() in ("KEY", "INDEX"):
        c.i += 1
        if c.peek() != "(":
            name = c.name()
        return "index", c.columns(), name
    if name:
        raise Unreadable
    return None


def op(operation, table=None, **fields):
    return dict(op=operation, table=table, **fields)


def with_inline(operation, table, column, inline):
    return [operation] + [op("add_constraint", table, kind=kind, columns=[column], name=None) for kind in inline]


# Clauses that say how the statement runs, not what the table holds
TABLE_OPTIONS = ("ALGORITHM", "LOCK", "AUTO_INCREMENT")


def using_value(tokens, column):
    """The two cases we can tell without evaluating a PostgreSQL expression."""
    while len(tokens) > 2 and tokens[0].text == "(" and tokens[-1].text == ")":
        tokens = tokens[1:-1]
    if len(tokens) == 1:
        token = tokens[0]
        if token.kind in ("string", "block") or token.upper in ("NULL", "TRUE", "FALSE"):
            return "constant"
        if token.kind in ("word", "ident"):
            name = lambda t: t.text if t.kind == "ident" else t.text.lower()
            if name(token) == name(column):
                return "column"
    if len(tokens) == 2 and tokens[0].text in ("+", "-"):
        tokens = tokens[1:]
    if len(tokens) == 1 and tokens[0].kind == "word" and re.fullmatch(r"\d+(?:\.\d+)?", tokens[0].text):
        return "constant"
    return "unknown"


def alter_clause(c, table):
    forms = c.forms
    if "table_options" in forms and c.peek() in TABLE_OPTIONS:
        c.i = len(c.t)
        return []
    if c.take("ADD"):
        explicit = c.take("COLUMN")
        if not explicit:
            found = table_constraint(c)
            if found:
                kind, columns, name = found
                if kind in ("index", "unique_index"):
                    return [op("add_index", table, columns=columns, unique=kind == "unique_index", concurrent=False, name=name)]
                return [op("add_constraint", table, kind=kind, columns=columns, name=name)]
        c.take("IF", "NOT", "EXISTS")
        column = c.name()
        col, inline = definition(c)
        return with_inline(op("add_column", table, column=column, definition=col), table, column, inline)
    if c.take("DROP"):
        if "drop_foreign_key" in forms and c.take("FOREIGN", "KEY"):
            return [op("drop_constraint", table, kind="foreign", name=c.name())]
        if "drop_primary_key" in forms and c.take("PRIMARY", "KEY"):
            return [op("drop_constraint", table, kind="primary", name=None)]
        if "index_clauses" in forms and (c.take("INDEX") or c.take("KEY")):
            return [op("drop_index", table, name=c.name())]
        if c.take("CONSTRAINT") or c.take("CHECK"):
            c.take("IF", "EXISTS")
            return [op("drop_constraint", table, kind=None, name=c.name())]
        if c.peek() in ("INDEX", "KEY", "FOREIGN", "PRIMARY", "PARTITION", "DEFAULT"):
            raise Unreadable
        c.take("COLUMN")
        c.take("IF", "EXISTS")
        column = c.name()
        c.take("CASCADE") or c.take("RESTRICT")
        if not c.done():
            raise Unreadable
        return [op("drop_column", table, column=column)]
    if c.take("RENAME"):
        if c.take("TO") or c.take("AS"):
            return [op("rename_table", table, new=c.name())]
        if c.peek() in ("INDEX", "KEY", "CONSTRAINT"):
            raise Unreadable
        c.take("COLUMN")
        column = c.name()
        c.expect("TO")
        return [op("rename_column", table, column=column, new=c.name())]
    if "modify" in forms and c.take("MODIFY"):
        c.take("COLUMN")
        column = c.name()
        col, inline = definition(c)
        return with_inline(op("alter_column", table, column=column, definition=col, replaces=True), table, column, inline)
    if "change" in forms and c.take("CHANGE"):
        c.take("COLUMN")
        column, new = c.name(), c.name()
        col, inline = definition(c)
        renamed = [op("rename_column", table, column=column, new=new)] if new != column else []
        return renamed + with_inline(op("alter_column", table, column=new, definition=col, replaces=True), table, new, inline)
    if c.take("ALTER"):
        c.take("COLUMN")
        column_token = c.t[c.i] if not c.done() else None
        column = c.name()
        changed, rewrite = None, {}
        if c.take("SET", "DEFAULT"):
            start = c.i
            c.i = len(c.t)
            changed = dict(default=c.written(start))
        elif c.take("DROP", "DEFAULT"):
            changed = dict(default=None)
        elif "alter_type" in forms:
            if c.take("SET", "NOT", "NULL"):
                changed = dict(nullable=False)
            elif c.take("DROP", "NOT", "NULL"):
                changed = dict(nullable=True)
            elif c.take("TYPE") or c.take("SET", "DATA", "TYPE"):
                changed = {}
                column_type(c, changed)
                if c.take("COLLATE"):
                    changed["collation"] = c.name()
                if c.take("USING"):
                    start = c.i
                    c.i = len(c.t)
                    if start == c.i:
                        raise Unreadable
                    rewrite = dict(using=c.written(start), using_value=using_value(c.t[start:], column_token))
        if changed is None or not c.done():
            raise Unreadable
        return [op("alter_column", table, column=column, definition=changed, replaces=False, **rewrite)]
    raise Unreadable


def create_table(c):
    if_not_exists = c.take("IF", "NOT", "EXISTS")
    table = c.name()
    unread = [op("other", table, creates=True)]     # the table is made here, with columns that are not read
    if c.peek() != "(" or c.peek(1) == "LIKE":
        return unread
    columns, constraints = {}, []
    for part in split_commas(c.group()):
        p = Cursor(part, c.sql, c.profile)
        if p.peek() in ("LIKE", "EXCLUDE"):
            return unread
        try:
            found = table_constraint(p)
            if found:
                kind, cols, name = found
                if kind != "index":
                    constraints.append(dict(kind="unique" if kind == "unique_index" else kind, columns=cols, name=name))
                continue
            column = p.name()
            columns[column], inline = definition(p)
        except Unreadable:
            return unread
        constraints += [dict(kind=kind, columns=[column], name=None) for kind in inline]
    while not c.done():
        if c.take("AS") or c.peek() == "SELECT":
            return unread
        c.i += 1
    return [op("create_table", table, columns=columns, constraints=constraints, if_not_exists=if_not_exists)]


def has_where(c):
    depth = 0
    for t in c.t[c.i:]:
        depth += {"(": 1, ")": -1}.get(t.text, 0)
        if not depth and t.upper == "WHERE":
            return True
    return False


def statement(c):
    if c.take("CREATE"):
        if c.take("TABLE"):
            return create_table(c)
        unique = c.take("UNIQUE")
        c.expect("INDEX")
        concurrent = "concurrently" in c.forms and c.take("CONCURRENTLY")
        c.take("IF", "NOT", "EXISTS")
        name = None if c.peek() == "ON" else c.name()
        if c.take("USING"):
            c.i += 1
        c.expect("ON")
        c.take("ONLY")
        table = c.name()
        if c.take("USING"):
            c.i += 1
        return [op("add_index", table, columns=c.columns(), unique=unique, concurrent=concurrent, name=name)]
    if c.take("DROP", "TABLE"):
        if_exists = c.take("IF", "EXISTS")
        out = [op("drop_table", c.name(), if_exists=if_exists)]
        while c.take(","):
            out.append(op("drop_table", c.name(), if_exists=if_exists))
        return out
    if c.take("DROP", "INDEX"):
        if "concurrently" in c.forms:
            c.take("CONCURRENTLY")
        c.take("IF", "EXISTS")
        name = c.name()
        return [op("drop_index", c.name() if c.take("ON") else None, name=name)]
    if "rename_table_statement" in c.forms and c.take("RENAME", "TABLE"):
        out = []
        while True:
            table = c.name()
            c.expect("TO")
            out.append(op("rename_table", table, new=c.name()))
            if not c.take(","):
                return out
    if c.take("ALTER", "TABLE"):
        c.take("IF", "EXISTS")
        c.take("ONLY")
        table = c.name()
        out = []
        for part in split_commas(c.t[c.i:]):
            try:
                p = Cursor(part, c.sql, c.profile)
                found = alter_clause(p, table)
                if not p.done():
                    raise Unreadable
                out += found
            except Unreadable:
                out.append(op("other", table))
        return out
    if c.take("UPDATE"):
        c.take("LOW_PRIORITY")
        c.take("IGNORE")
        c.take("ONLY")
        return [op("update", c.name(), has_where=has_where(c))]
    if c.take("DELETE", "FROM"):
        c.take("ONLY")
        return [op("delete", c.name(), has_where=has_where(c))]
    if c.take("INSERT"):
        c.take("IGNORE")
        c.expect("INTO")
        return [op("insert", c.name())]
    raise Unreadable


def parse(sql, profile):
    """The operations of a migration in order, each with the line its statement starts on."""
    out = []
    for tokens in statements(sql, profile):
        c = Cursor(tokens, sql, profile)
        try:
            if any(t.kind == "open" for t in tokens):      # a quote or comment that never closes
                raise Unreadable
            found = statement(c)
        except Unreadable:
            found = [op("other")]
        first = sql[tokens[0].start:tokens[-1].end].split("\n")[0].strip()[:120]
        for o in found:
            if o["op"] == "other":
                o["first_line"] = first
            o["line"] = tokens[0].line
            out.append(o)
    return out
