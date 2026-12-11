"""Tests of the Flyway extractor of pr-focus: migration names, the SQL dialect profiles, and the rules over the before and
after directories in fixtures/stored/flyway. Run: python3 test_flyway.py"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import flyway                       # noqa: E402
import flyway_files                 # noqa: E402
import sql_dialects                 # noqa: E402
from source import DirPairSource    # noqa: E402

FIXTURES = os.path.join(HERE, "..", "fixtures", "stored", "flyway")
B, C = "breaking", "check"


def per_db(name, *rows, dbs=("mysql", "pg")):
    return {f"{name}-{db}": list(rows) for db in dbs}


# case -> (rule, level, a substring of the subject). The (rule, level) set of a case is exactly that of its rows.
EXPECTED = {
    **per_db("f1-edited", ("F1", B, "V1__init")),
    **per_db("f1-deleted", ("F1", B, "V2__seed")),
    **per_db("f2-below-highest", ("F2", B, "V2__late")),
    **per_db("f3-shared-version", ("F3", B, "V2")),
    **per_db("f4-java-added", ("F4", C, "V2__Backfill")),
    **per_db("f5-drop-table", ("F5", B, "loan")),
    **per_db("f5-drop-column", ("F5", B, "note")),
    **per_db("f5-recreate", ("F5", B, "loan")),
    **per_db("drop-create-new"),
    **per_db("f6-rename-table", ("F6", B, "loan")),
    **per_db("f6-rename-column", ("F6", B, "note")),
    **per_db("f7-required-column", ("F7", B, "branch")),
    **per_db("f8-narrower", ("F8", B, "code")),
    **per_db("f8-precision", ("F8", B, "fee")),
    **per_db("f8-not-null", ("F8", B, "note")),
    "f8-modify-loses-default-mysql": [("F8", B, "state")],
    **per_db("f8-drop-default", ("F8", B, "state")),
    "f8-modify-loses-auto-increment-mysql": [("F8", B, "id")],
    **per_db("widened"),
    "f9-adds-auto-increment-mysql": [("F9", C, "shelf")],
    "f9-charset-mysql": [("F9", C, "code")],
    "f9-collation-pg": [("F9", C, "code")],
    **per_db("f9-unknown-type", ("F9", C, "payload")),
    **per_db("f10-unique-constraint", ("F10", B, "code")),
    "f10-unique-key-mysql": [("F10", B, "code")],
    "f10-unique-index-pg": [("F10", B, "code")],
    **per_db("f10-primary-key", ("F10", B, "shelf")),
    **per_db("f11-foreign-key", ("F11", C, "loan")),
    "f12-blocking-index-pg": [("F12", C, "loan")],
    "f12-concurrent-pg": [],
    "add-key-mysql": [],
    **per_db("f13-unbounded", ("F13", C, "loan"), ("F13", C, "member")),
    "f14-drop-index-mysql": [("F14", C, "idx_loan_note")],
    "f14-drop-index-pg": [("F14", C, "idx_loan_note")],
    "f14-drop-foreign-key-mysql": [("F14", C, "loan")],
    "f14-drop-primary-key-mysql": [("F14", C, "shelf")],
    "f14-drop-constraint-pg": [("F14", C, "loan")],
    **per_db("f15-other", ("F15", C, "")),
    **per_db("safe"),
    **per_db("lexical", ("F15", C, "")),
    "multi-clause-mysql": [("F5", B, "note"), ("F7", B, "branch")],
    "multi-clause-pg": [("F5", B, "note"), ("F7", B, "branch")],
    # the rename is judged under the old name, then the definition under the new one
    "change-renames-and-retypes-mysql": [("F6", B, "code"), ("F8", B, "reference")],
    **per_db("inline-unique-references", ("F10", B, "isbn"), ("F11", C, "loan")),
    **per_db("create-like", ("F15", C, "")),
    **per_db("unfollowed-table", ("F5", C, "archive")),
    "version-numeric-order-mysql": [],
    "version-below-numeric-mysql": [("F2", B, "V8_2_79")],
    "replay-version-order-mysql": [("F8", B, "code")],
    "config-validate-off-mysql": [("F1", B, "V1__init")],
    "config-validate-unknown-mysql": [("F1", C, "V1__init")],
    "config-validate-on-yml-pg": [("F1", B, "V1__init")],
    "config-out-of-order-unknown-pg": [("F2", C, "V2__late")],
    "config-locations-properties-mysql": [("F5", B, "loan")],
    "config-locations-yml-mysql": [("F5", B, "loan")],
    "config-init-sql-mysql": [("F11", C, "loan")],
    "two-modules": [("F12", C, "loan")],
    "detect-url-pg": [("F12", C, "loan")],
    "detect-tells-pg": [("F12", C, "loan")],
    "detect-both-drivers-url-pg": [("F12", C, "loan")],
    "detect-pom-over-h2-url-pg": [("F12", C, "loan")],
    "generic-drop-table": [("F5", B, "loan")],
    "location-without-dependency": [("F5", B, "loan")],
    **per_db("legacy-drop-table", ("F5", C, "legacy")),
    **per_db("legacy-drop-columns", ("F5", C, "legacy.a"), ("F5", C, "legacy.b")),
    **per_db("legacy-required-column", ("F7", C, "legacy.x")),
    **per_db("legacy-drop-if-exists"),
    **per_db("create-if-not-exists", ("F5", B, "member.email")),
    "escape-string-pg": [("F5", B, "member")],
    "config-locations-vendor-mysql": [("F5", B, "loan")],
    "config-locations-placeholder-mysql": [("F5", B, "loan")],
    "config-locations-inline-list-mysql": [("F5", B, "loan"), ("F5", B, "shelf")],
    "config-profile-locations-mysql": [("F5", B, "loan")],
    "config-profile-out-of-order-pg": [("F2", C, "V2__late")],
    "config-multi-document-pg": [("F2", C, "V2__late")],
    **per_db("one-history-two-locations", ("F3", B, "V2")),
    "separate-directories-without-build": [],
    "f8-varchar-to-tinytext-mysql": [("F8", B, "code")],
    "f8-decimal-bare-mysql": [("F8", B, "code")],
    "f8-datetime-loses-fsp-mysql": [("F8", B, "code")],
    "f8-char-bare-mysql": [("F8", B, "code")],
    "display-width-mysql": [],
    "unbounded-numeric-pg": [],
    "unbounded-varchar-pg": [],
    # a column that code or an unread statement may have added
    **per_db("java-column-drop", ("F5", C, "code")),
    **per_db("java-column-rename", ("F6", C, "code")),
    **per_db("java-column-modify", ("F8", C, "code")),
    **per_db("unread-column-drop", ("F5", C, "code")),
    **per_db("followed-unknown-column"),
    # the copy itself is not read, and what follows it touches only the new table
    **{case: rows for how in ("like", "select") for then in ("index", "drop-column", "drop-table")
       for case, rows in per_db(f"new-copy-{how}-{then}", ("F15", C, "loan_new")).items()},
    **per_db("moved-to-subdirectory"),
    **per_db("module-renamed"),
    **per_db("f11-check-constraint", ("F11", C, "loan")),
    # a check written inline on a column of an existing table
    "f11-modify-check-mysql": [("F11", C, "person")],
    **per_db("f11-add-column-check", ("F11", C, "person")),
    **per_db("create-table-check"),
    "create-fulltext-key-mysql": [],
    "create-spatial-key-mysql": [],
}
# What is read past an unterminated quote is not specified, only that the migration is not passed in silence
UNTERMINATED = ("unterminated-quote-mysql", "unterminated-quote-pg")
# An edited Java migration is also an edited versioned file, so F1 may come with its F4
JAVA_CHANGED = ("f4-java-changed-mysql", "f4-java-changed-pg")
NO_FLYWAY = "no-flyway"


def source(case):
    return DirPairSource(os.path.join(FIXTURES, case, "before"), os.path.join(FIXTURES, case, "after"))


def run(case):
    return flyway.extract(source(case))


def shown(found):
    return [(f["rule"], f["level"], f["subject"]) for f in found]


class Names(unittest.TestCase):
    def assert_name(self, filename, kind, version, description):
        got = flyway_files.parse_name(filename)
        self.assertIsNotNone(got, filename)
        self.assertEqual((got["kind"], got["version"]), (kind, version), filename)
        self.assertEqual(got["description"].replace("_", " "), description, filename)

    def test_versioned_repeatable_undo_and_class_names(self):
        for row in (("V1__init.sql", "versioned", (1,), "init"),
                    ("V0.sql", "versioned", (0,), ""),
                    ("V8_2_100__add_fee.sql", "versioned", (8, 2, 100), "add fee"),
                    ("V1.2__dotted.sql", "versioned", (1, 2), "dotted"),
                    ("R__views.sql", "repeatable", None, "views"),
                    ("U2__undo_it.sql", "undo", (2,), "undo it"),
                    ("V1_2__Another_user.java", "versioned", (1, 2), "Another user"),
                    ("V1_2__Another_user.kt", "versioned", (1, 2), "Another user"),
                    ("R__Refresh.java", "repeatable", None, "Refresh")):
            with self.subTest(row[0]):
                self.assert_name(*row)

    def test_other_files_are_not_migrations(self):
        for name in ("init.sql", "V__none.sql", "V1_init.sql", "README.md", "V1__init.txt", "Version.java", "schema.sql"):
            with self.subTest(name):
                self.assertIsNone(flyway_files.parse_name(name))

    def test_versions_compare_numerically_without_trailing_zeros(self):
        version = lambda name: flyway_files.parse_name(name + "__x.sql")["version"]
        self.assertEqual(version("V1.0"), (1,))
        self.assertEqual(version("V1_0_0"), version("V1"))
        self.assertEqual(version("V2_1"), version("V2.1"))
        self.assertEqual(version("V0_0"), (0,))
        self.assertLess(version("V8_2_79"), version("V8_2_100"))
        self.assertLess(version("V2"), version("V10"))


class Parsing(unittest.TestCase):
    PROFILES = ("mysql", "postgresql")

    def assert_ops(self, sql, expected, profiles=PROFILES):
        """The operations in order. Each is compared on the fields its expectation names, a col_def as a whole."""
        for profile in profiles:
            with self.subTest(profile=profile, sql=sql):
                got = sql_dialects.parse(sql, profile)
                self.assertEqual([o["op"] for o in got], [e["op"] for e in expected], got)
                for op, want in zip(got, expected):
                    self.assertEqual({k: op.get(k, "<absent>") for k in want}, want)

    def test_create_table_columns_and_constraints(self):
        sql = ("CREATE TABLE shelf (\n  id BIGINT NOT NULL,\n  label VARCHAR(20) DEFAULT 'a,b;c',\n  fee DECIMAL(10,2) NULL,\n"
               "  PRIMARY KEY (id),\n  CONSTRAINT uq_label UNIQUE (label)\n);\n")
        columns = {"id": dict(type="bigint", nullable=False), "label": dict(type="varchar", length=20, default="'a,b;c'"),
                   "fee": dict(type="decimal", precision=10, scale=2, nullable=True)}
        self.assert_ops(sql, [dict(op="create_table", table="shelf", columns=columns, line=1)])
        for profile in (*self.PROFILES, "generic"):
            got = sql_dialects.parse(sql, profile)[0]["constraints"]
            self.assertEqual([(c["kind"], list(c["columns"]), c["name"]) for c in got],
                             [("primary", ["id"], None), ("unique", ["label"], "uq_label")], profile)

    def test_lines_are_where_each_statement_starts(self):
        self.assert_ops("-- first\n\nDROP TABLE a;\n/* two\n lines */\nDROP TABLE IF EXISTS b;\n",
                        [dict(op="drop_table", table="a", if_exists=False, line=3),
                         dict(op="drop_table", table="b", if_exists=True, line=6)], (*self.PROFILES, "generic"))

    def test_table_and_column_statements(self):
        every = (*self.PROFILES, "generic")
        self.assert_ops("ALTER TABLE a RENAME TO b;", [dict(op="rename_table", table="a", new="b")], every)
        self.assert_ops("ALTER TABLE a ADD COLUMN c INT NOT NULL DEFAULT 0;",
                        [dict(op="add_column", table="a", column="c", definition=dict(type="int", nullable=False, default="0"))], every)
        self.assert_ops("ALTER TABLE a DROP COLUMN c;", [dict(op="drop_column", table="a", column="c")], every)
        self.assert_ops("ALTER TABLE a RENAME COLUMN c TO d;", [dict(op="rename_column", table="a", column="c", new="d")], every)

    def test_a_multi_clause_alter_gives_one_operation_per_clause(self):
        self.assert_ops("ALTER TABLE a\n  DROP COLUMN b,\n  ADD COLUMN c DECIMAL(6,1),\n  DROP COLUMN d;",
                        [dict(op="drop_column", column="b", line=1),
                         dict(op="add_column", column="c", definition=dict(type="decimal", precision=6, scale=1), line=1),
                         dict(op="drop_column", column="d", line=1)])

    def test_data_statements(self):
        self.assert_ops("UPDATE a SET x = 'where';\nUPDATE a SET x = 1 WHERE id = 2;\nDELETE FROM a;\n"
                        "DELETE FROM a WHERE id = 1;\nINSERT INTO a (x) VALUES (1);",
                        [dict(op="update", table="a", has_where=False), dict(op="update", table="a", has_where=True),
                         dict(op="delete", table="a", has_where=False), dict(op="delete", table="a", has_where=True),
                         dict(op="insert", table="a")], (*self.PROFILES, "generic"))

    def test_mysql_update_ignore_names_the_table(self):
        self.assert_ops("UPDATE IGNORE a SET x = 1;", [dict(op="update", table="a", has_where=False)], ("mysql",))

    def test_mysql_fulltext_and_spatial_keys_do_not_hide_the_table(self):
        for kind in ("FULLTEXT", "SPATIAL"):
            for keyword in ("KEY", "INDEX"):
                self.assert_ops(f"CREATE TABLE a (id BIGINT, body TEXT, {kind} {keyword} ft (body));",
                                [dict(op="create_table", table="a",
                                      columns=dict(id=dict(type="bigint"), body=dict(type="text")))], ("mysql",))

    def test_mysql_modify_replaces_the_whole_definition(self):
        self.assert_ops("ALTER TABLE a MODIFY c VARCHAR(30) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;",
                        [dict(op="alter_column", table="a", column="c", replaces=True,
                              definition=dict(type="varchar", length=30, charset="utf8mb4", collation="utf8mb4_bin"))], ("mysql",))
        self.assert_ops("ALTER TABLE a MODIFY COLUMN id BIGINT NOT NULL AUTO_INCREMENT;",
                        [dict(op="alter_column", column="id", replaces=True,
                              definition=dict(type="bigint", nullable=False, auto_increment=True))], ("mysql",))

    def test_mysql_change_is_a_rename_then_a_definition(self):
        self.assert_ops("ALTER TABLE a CHANGE old fresh BIGINT NOT NULL;",
                        [dict(op="rename_column", table="a", column="old", new="fresh"),
                         dict(op="alter_column", table="a", column="fresh", replaces=True,
                              definition=dict(type="bigint", nullable=False))], ("mysql",))

    def test_alter_column_carries_only_the_changed_attribute(self):
        def alter(clause, definition, profiles):
            self.assert_ops(f"ALTER TABLE a ALTER COLUMN c {clause};",
                            [dict(op="alter_column", table="a", column="c", definition=definition, replaces=False)], profiles)
        alter("SET DEFAULT 5", dict(default="5"), self.PROFILES)
        # a dropped default is written, so the key is there and holds no value
        alter("DROP DEFAULT", dict(default=None), self.PROFILES)
        alter("TYPE varchar(40)", dict(type="varchar", length=40), ("postgresql",))
        alter("SET NOT NULL", dict(nullable=False), ("postgresql",))
        alter("DROP NOT NULL", dict(nullable=True), ("postgresql",))

    def test_index_statements(self):
        self.assert_ops("ALTER TABLE a ADD KEY k (x, y), ADD INDEX i (z), ADD UNIQUE KEY u (w), ADD UNIQUE INDEX v (q);",
                        [dict(op="add_index", table="a", columns=cols, unique=unique, concurrent=False, name=name)
                         for cols, unique, name in ((["x", "y"], False, "k"), (["z"], False, "i"), (["w"], True, "u"),
                                                    (["q"], True, "v"))], ("mysql",))
        self.assert_ops("ALTER TABLE a DROP KEY k, DROP INDEX i;",
                        [dict(op="drop_index", table="a", name="k"), dict(op="drop_index", table="a", name="i")], ("mysql",))
        self.assert_ops("CREATE UNIQUE INDEX u ON a (x);",
                        [dict(op="add_index", table="a", columns=["x"], unique=True, concurrent=False, name="u")])
        self.assert_ops("CREATE INDEX CONCURRENTLY i ON a (x);",
                        [dict(op="add_index", table="a", columns=["x"], unique=False, concurrent=True, name="i")], ("postgresql",))
        self.assert_ops("DROP INDEX i;", [dict(op="drop_index", table=None, name="i")], ("postgresql",))

    def test_constraint_statements(self):
        every = (*self.PROFILES, "generic")
        for sql, kind, columns, name in (
                ("ADD CONSTRAINT u UNIQUE (x)", "unique", ["x"], "u"),
                ("ADD PRIMARY KEY (x)", "primary", ["x"], None),
                ("ADD CONSTRAINT f FOREIGN KEY (x) REFERENCES b (id)", "foreign", ["x"], "f"),
                ("ADD FOREIGN KEY (x) REFERENCES b (id)", "foreign", ["x"], None)):
            self.assert_ops(f"ALTER TABLE a {sql};",
                            [dict(op="add_constraint", table="a", kind=kind, columns=columns, name=name)], every)
        self.assert_ops("ALTER TABLE a ADD CONSTRAINT positive CHECK (x > 0);",
                        [dict(op="add_constraint", table="a", kind="check", name="positive")], every)
        self.assert_ops("ALTER TABLE a DROP FOREIGN KEY f;", [dict(op="drop_constraint", kind="foreign", name="f")], ("mysql",))
        self.assert_ops("ALTER TABLE a DROP PRIMARY KEY;", [dict(op="drop_constraint", kind="primary", name=None)], ("mysql",))
        self.assert_ops("ALTER TABLE a DROP CONSTRAINT f;", [dict(op="drop_constraint", table="a", kind=None, name="f")],
                        ("postgresql",))

    def test_inline_unique_primary_and_references_also_add_the_constraint(self):
        for clause, kind in (("UNIQUE", "unique"), ("PRIMARY KEY", "primary"), ("REFERENCES b (id)", "foreign")):
            self.assert_ops(f"ALTER TABLE a ADD COLUMN c BIGINT {clause}, ADD COLUMN d INT;",
                            [dict(op="add_column", column="c"),
                             dict(op="add_constraint", table="a", kind=kind, columns=["c"], name=None),
                             dict(op="add_column", column="d")])
        self.assert_ops("ALTER TABLE a MODIFY c BIGINT UNIQUE;",
                        [dict(op="alter_column", column="c"), dict(op="add_constraint", kind="unique", columns=["c"])], ("mysql",))

    def test_create_table_without_its_columns_is_other(self):
        for sql in ("CREATE TABLE a LIKE b;", "CREATE TABLE a AS SELECT * FROM b;"):
            self.assert_ops(sql, [dict(op="other", table="a")])
        self.assert_ops("CREATE TABLE a (LIKE b INCLUDING ALL);", [dict(op="other", table="a")], ("postgresql",))

    def test_what_a_profile_cannot_parse_is_other_with_its_first_line(self):
        got = sql_dialects.parse("GRANT SELECT\n  ON a TO b;", "generic")
        self.assertEqual([(o["op"], o["line"]) for o in got], [("other", 1)])
        self.assertTrue(got[0]["first_line"].startswith("GRANT SELECT"), got)
        self.assert_ops("ALTER TABLE a MODIFY c INT;", [dict(op="other")], ("generic", "postgresql"))

    def test_mysql_hash_comments_delimiter_blocks_and_quotes(self):
        sql = ("# DROP TABLE x;\nDELIMITER //\nCREATE TRIGGER t BEFORE UPDATE ON a FOR EACH ROW BEGIN\n  DELETE FROM b;\n"
               "END //\nDELIMITER ;\nDROP TABLE `c`; # DROP TABLE y;\n/*!40101 SET NAMES utf8 */;\n")
        got = sql_dialects.parse(sql, "mysql")
        self.assertEqual([(o["op"], o["line"]) for o in got if o["op"] != "other"], [("drop_table", 7)], got)
        self.assertEqual(got[0]["op"], "other")
        self.assertEqual(got[0]["line"], 3)
        self.assertEqual(got[1]["table"], "c")

    def test_postgresql_dollar_blocks_and_quoted_identifiers(self):
        for tag in ("$$", "$body$"):
            sql = f"CREATE FUNCTION f() RETURNS void AS {tag}\n  DELETE FROM b; DROP TABLE x;\n{tag} LANGUAGE sql;\nDROP TABLE \"c\";"
            self.assert_ops(sql, [dict(op="other", line=1), dict(op="drop_table", table="c", line=4)], ("postgresql",))


class Rules(unittest.TestCase):
    def migrations(self, before, after):
        with tempfile.TemporaryDirectory() as tmp:
            base, head = Path(tmp) / "before", Path(tmp) / "after"
            for root, files in ((base, before), (head, after)):
                for path, body in files.items():
                    target = root / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(body, encoding="utf-8")
            return flyway.extract(DirPairSource(base, head))["findings"]

    def type_migration(self, driver, create, alter):
        before = {"build.gradle.kts": driver, "db/migration/V1__init.sql": create}
        return self.migrations(before, {**before, "db/migration/V2__type.sql": alter})

    def test_postgresql_type_change_with_using_reports_value_rewrites(self):
        for expression, expected in (("0", [("F8", B, "invoices.amount")]),
                                     ("abs(amount)", [("F9", C, "invoices.amount")]),
                                     ("amount", [])):
            with self.subTest(expression=expression):
                found = self.type_migration("flyway-database-postgresql", "CREATE TABLE invoices (amount INT);",
                                            f"ALTER TABLE invoices ALTER COLUMN amount TYPE BIGINT USING {expression};")
                self.assertEqual(shown(found), expected)
                if expected:
                    self.assertIn(f"`{expression}`", found[0]["reason"])

        found = self.type_migration("flyway-database-postgresql", "CREATE TABLE invoices (LIKE existing_invoices);",
                                    "ALTER TABLE invoices ALTER COLUMN amount TYPE BIGINT USING 0;")
        self.assertEqual(shown(found), [("F8", B, "invoices.amount")])

    def test_moving_a_version_between_modules_reports_removal_and_duplicate(self):
        old, new = "a/db/migration/V1__init.sql", "b/db/migration/V1__init.sql"
        migration = "CREATE TABLE invoices (amount INT);"
        unchanged = {"a/build.gradle.kts": "flyway-database-postgresql",
                     "b/build.gradle.kts": "flyway-database-postgresql",
                     "b/db/migration/V1__base.sql": "CREATE TABLE receipts (amount INT);"}
        found = self.migrations({**unchanged, old: migration}, {**unchanged, new: migration})
        self.assertEqual([(f["rule"], f["level"], f["evidence"][0]["path"], f["evidence"][0]["side"]) for f in found],
                         [("F1", B, old, "base"), ("F3", B, new, "head")])

    def test_a_renamed_module_keeps_history_after_an_unrelated_build_edit(self):
        driver = 'dependencies { implementation("org.flywaydb:flyway-database-postgresql") }'
        migration = "CREATE TABLE invoices (amount INT);"
        found = self.migrations({"old/build.gradle.kts": driver,
                                 "old/db/migration/V1__init.sql": migration},
                                {"new/build.gradle.kts": driver + "\n// Database dependencies",
                                 "new/db/migration/V1__init.sql": migration})
        self.assertEqual(shown(found), [])

    def test_a_deleted_versioned_code_migration_has_base_evidence(self):
        unchanged = {"build.gradle.kts": "flyway-database-postgresql",
                     "db/migration/V1__init.sql": "CREATE TABLE invoices (amount INT);"}
        for extension in ("java", "kt"):
            with self.subTest(extension=extension):
                migration = f"src/main/{'java' if extension == 'java' else 'kotlin'}/db/migration/V2__Backfill.{extension}"
                found = self.migrations({**unchanged, migration: "class V2__Backfill {}"}, unchanged)
                self.assertEqual(shown(found), [("F1", B, f"V2__Backfill.{extension}")])
                self.assertEqual((found[0]["evidence"][0]["path"], found[0]["evidence"][0]["side"]), (migration, "base"))

    def test_mysql_integer_changes_compare_signed_and_unsigned_ranges(self):
        for before, after, expected in (("INT UNSIGNED", "INT", [("F8", B, "invoices.amount")]),
                                        ("INT", "INT UNSIGNED", [("F8", B, "invoices.amount")]),
                                        ("INT(10) ZEROFILL", "INT", [("F8", B, "invoices.amount")]),
                                        ("INT UNSIGNED", "BIGINT", [])):
            with self.subTest(before=before, after=after):
                found = self.type_migration("flyway-mysql", f"CREATE TABLE invoices (amount {before});",
                                            f"ALTER TABLE invoices MODIFY COLUMN amount {after};")
                self.assertEqual(shown(found), expected)

    def test_every_fixture_has_an_expectation(self):
        self.assertEqual(sorted(os.listdir(FIXTURES)), sorted([*EXPECTED, *JAVA_CHANGED, *UNTERMINATED, NO_FLYWAY]))

    def test_each_case_reports_exactly_its_findings(self):
        for case, rows in EXPECTED.items():
            with self.subTest(case):
                found = run(case)["findings"]
                self.assertEqual({(f["rule"], f["level"]) for f in found}, {r[:2] for r in rows}, shown(found))
                for rule, level, name in rows:
                    self.assertTrue(any((f["rule"], f["level"]) == (rule, level) and name in f["subject"] for f in found),
                                    f"no {level} {rule} about {name}: {shown(found)}")

    def test_a_changed_java_migration_is_a_check(self):
        for case in JAVA_CHANGED:
            with self.subTest(case):
                rules = {(f["rule"], f["level"]) for f in run(case)["findings"]}
                self.assertIn(("F4", C), rules)
                self.assertLessEqual({r for r, _ in rules}, {"F1", "F4"})

    def test_an_unterminated_quote_is_at_least_a_check(self):
        for case in UNTERMINATED:
            with self.subTest(case):
                found = run(case)["findings"]
                self.assertIn(("F15", C), {(f["rule"], f["level"]) for f in found}, shown(found))

    def test_shape_ids_and_evidence(self):
        for case in [*EXPECTED, *JAVA_CHANGED, *UNTERMINATED]:
            with self.subTest(case):
                src = source(case)
                result = flyway.extract(src)
                self.assertEqual(result["name"], "flyway")
                for key, kind in (("config", dict), ("limitations", list), ("not_checked", list), ("findings", list)):
                    self.assertIsInstance(result[key], kind, key)
                for f in result["findings"]:
                    self.assertEqual(f["extractor"], "flyway")
                    self.assertRegex(f["id"], rf"^flyway:.+#{f['rule']}$")
                    self.assertTrue(f["reason"] and f["evidence"], f["id"])
                    for e in f["evidence"]:
                        at = src.base_source() if e["side"] == "base" else src
                        self.assertIn(e["side"], ("base", "head"))
                        self.assertIn(e["path"], at.all_files())
                        self.assertTrue(1 <= e["line"] <= len(at.lines(e["path"])), e)


class Details(unittest.TestCase):
    def only(self, case, rule):
        found = [f for f in run(case)["findings"] if f["rule"] == rule]
        self.assertEqual(len(found), 1, shown(found))
        return found[0]

    def test_java_migrations_are_not_checked(self):
        for case in ("f4-java-added-mysql", *JAVA_CHANGED):
            with self.subTest(case):
                paths = [n["path"] for n in run(case)["not_checked"]]
                self.assertIn("src/main/java/db/migration/V2__Backfill.java", paths)

    def test_other_shows_the_first_line_of_the_statement(self):
        f = self.only("f15-other-pg", "F15")
        self.assertIn("GRANT SELECT ON loan", f"{f['subject']} {f['reason']} {f['before']} {f['after']}")

    def test_a_table_the_replay_cannot_follow_is_a_limitation(self):
        for db in ("mysql", "pg"):
            with self.subTest(db):
                limits = run(f"unfollowed-table-{db}")["limitations"]
                self.assertTrue(any("archive" in text for text in limits), limits)

    def test_the_reason_of_an_edited_migration_follows_validate_on_migrate(self):
        on, off = self.only("f1-edited-mysql", "F1"), self.only("config-validate-off-mysql", "F1")
        self.assertNotEqual(on["reason"], off["reason"])

    def test_init_sql_lock_timeout_is_part_of_the_foreign_key_reason(self):
        self.assertIn("lock_wait_timeout", self.only("config-init-sql-mysql", "F11")["reason"])
        self.assertNotIn("10", self.only("f11-foreign-key-mysql", "F11")["subject"])

    def test_each_module_has_its_own_dialect_and_versions(self):
        evidence = self.only("two-modules", "F12")["evidence"]
        self.assertTrue(all(e["path"].startswith("inventory/") for e in evidence), evidence)

    def test_a_repository_with_no_known_database_is_read_as_generic_and_says_so(self):
        limits = run("generic-drop-table")["limitations"]
        self.assertTrue(any("generic" in text.lower() for text in limits), limits)

    def test_a_detected_dialect_is_not_called_generic(self):
        for case in ("safe-mysql", "safe-pg", "detect-url-pg", "detect-tells-pg", "detect-pom-over-h2-url-pg"):
            with self.subTest(case):
                limits = run(case)["limitations"]
                self.assertFalse(any("generic" in text.lower() for text in limits), limits)


    def test_a_location_placeholder_is_a_limitation(self):
        limits = run("config-locations-placeholder-mysql")["limitations"]
        self.assertTrue(any("location" in text.lower() for text in limits), limits)

    def test_a_setting_only_a_profile_changes_is_unknown(self):
        for case in ("config-profile-out-of-order-pg", "config-multi-document-pg"):
            with self.subTest(case):
                config = run(case)["config"]
                self.assertEqual([c["out_of_order"] for c in config.values()], ["unknown"], config)


class Applies(unittest.TestCase):
    def test_none_without_a_migration_location_or_a_flyway_dependency(self):
        self.assertIsNone(run(NO_FLYWAY))


if __name__ == "__main__":
    unittest.main()
