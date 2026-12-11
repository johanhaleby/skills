"""Tests of the Spring Data MongoDB extractor of pr-focus, over the before and after directories in
fixtures/stored/mongo. Run: python3 test_mongo.py"""
import os
import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import mongo                                   # noqa: E402
import stored                                  # noqa: E402
from source import DirPairSource, DirSource    # noqa: E402

FIXTURES = os.path.join(HERE, "..", "fixtures", "stored", "mongo")
B, C, OK = "breaking", "check", "compatible"


def both(name, *rows):
    return {f"{name}-kotlin": list(rows), f"{name}-java": list(rows)}


# case -> one (rule, level, name the subject holds) per finding, no more and no fewer
EXPECTED = {
    **both("m1-removed-renamed", ("M1", B, "isbn"), ("M1", B, "shelf"), ("M10", OK, "shelfCode")),
    "m2-added-required-kotlin": [("M2", B, "author")],
    "m2-added-required-java": [("M2", C, "pages"), ("M2", C, "author"), ("M2", B, "language")],
    "m3-tightened-kotlin": [("M3", B, "subtitle")],
    "m3-tightened-java": [("M3", B, "subtitle"), ("M3", C, "edition")],
    **both("m4-widened", ("M4", OK, "pages"), ("M4", OK, "weight")),
    **both("m4-changed", ("M4", B, "copies"), ("M4", B, "code"), ("M4", C, "acquired")),
    **both("m4-project-class", ("M1", B, "zip")),
    **both("m5-field-enum", ("M5", B, "TORN")),
    **{f"m5-{how}": [("M5", C, "POETRY")] for how in
       ("valueof-kotlin", "entries-kotlin", "generic-kotlin", "valueof-java", "values-java")},
    **both("m6-collection-renamed", ("M6", B, "books")),
    # two modules each map books with a Book, and only the one sorting first moves
    "m6-same-name-modules-kotlin": [("M6", B, "books")],
    **both("m7-alias-changed", ("M7", B, "LatePenalty")),
    **both("m7-subtype-renamed", ("M7", B, "LatePenalty")),
    **both("m7-alias-removed", ("M7", C, "books")),
    **both("m7-moved", ("M7", C, "books")),
    **both("m8-unique-added", ("M8", B, "isbn")),
    **both("m8-ttl-added", ("M8", B, "seen")),
    **both("m8-ttl-shortened", ("M8", B, "seen")),
    **both("m8-compound-added", ("M8", B, "isbn_branch")),
    **both("m9-index-removed", ("M9", C, "isbn")),
    **both("m9-version", ("M9", C, "revision")),
    "m10-compatible-kotlin": [("M10", OK, "title"), ("M10", OK, "blurb"), ("M10", OK, "copies"), ("M10", OK, "shelves")],
    "m10-compatible-java": [("M10", OK, "title"), ("M10", OK, "blurb"), ("M2", C, "copies"), ("M10", OK, "shelves")],
    # Spring Data may construct the class through a constructor that passes null, past the initializer
    "m2-initialized-java": [("M2", C, "status"), ("M10", OK, "note")],
    **both("nested-constant", ("M1", B, "colour")),
    "default-name-kotlin": [("M1", B, "street")],
    # legacyCode left every class, note only left Loan, branch is new to LoanSummary alone, note is new to LoanArchive
    "shared-collection-kotlin": [("M1", B, "legacyCode"), ("M2", B, "branch"), ("M10", OK, "note")],
    "polymorphic-subtype-kotlin": [("M1", B, "photo")],
    **both("id-renamed"),
    "pure-move-kotlin": [],
    "opaque-map-kotlin": [("M10", OK, "attributes")],
    "opaque-object-java": [("M10", OK, "payload")],
    "unresolved-name-kotlin": [],
    "index-ops-kotlin": [],
    "ignored-code-kotlin": [],
    "catalog-dependency-kotlin": [("M1", B, "title")],
    "pom-dependency-java": [("M1", B, "title")],
    # `/*` inside a Java comment opens nothing, since Java block comments do not nest
    "m1-slash-star-in-comment-java": [("M1", B, "isbn")],
    # the alias is declared in another file than the field
    "m4-typealias-kotlin": [("M4", B, "customer")],
    "m1-typealias-class-kotlin": [("M1", B, "zip")],
    "m1-generic-class-kotlin": [("M1", B, "vat")],
    "m1-generic-base-kotlin": [("M1", B, "vat")],
    # a stored `_class` still names Card, whose fields another subtype also holds
    "m7-subtype-replaced-kotlin": [("M7", B, "Card")],
    "m7-subtype-deleted-kotlin": [("M7", B, "Card")],
    "m3-element-tightened-kotlin": [("M3", B, "tags"), ("M3", B, "scores")],
    # documents without the field loaded through the default, and no longer do
    "m2-default-removed-kotlin": [("M2", C, "currency")],
    "m5-valueof-toplevel-kotlin": [("M5", C, "POETRY")],
    "m5-enum-valueof-java": [("M5", C, "POETRY")],
    # the type arguments in the initializer are not fields
    "generic-initializer-java": [],
    # the object subtype is still declared, only the field holding it is gone
    "m1-sealed-object-state-kotlin": [("M1", B, "state")],
    # a generic alias of List stores what List stores
    "typealias-collection-kotlin": [],
    "other-languages-kotlin": [],
}
# Cases where how many findings tell the story is left to the extractor
LEVELS_ONLY = {
    **both("m1-document-removed", ("M1", C)),
}
# A renamed class under the default name may also be reported as a class renamed with no alias
DEFAULT_RENAME = ("m6-default-name-kotlin", "m6-default-name-java")
NO_MONGO = "no-mongo-kotlin"


def side(case, name):
    return os.path.join(FIXTURES, case, name)


def source(case):
    return DirPairSource(side(case, "before"), side(case, "after"))


def run(case):
    return mongo.extract(source(case))


def levels(found):
    return {(f["rule"], f["level"]) for f in found}


class Reversed(DirSource):
    """The same directory with its files listed in the opposite order."""

    def all_files(self):
        return super().all_files()[::-1]


class Rules(unittest.TestCase):
    def test_every_fixture_has_an_expectation(self):
        self.assertEqual(sorted(os.listdir(FIXTURES)), sorted([*EXPECTED, *LEVELS_ONLY, *DEFAULT_RENAME, NO_MONGO]))

    def test_each_case_reports_exactly_its_findings(self):
        for case, rows in EXPECTED.items():
            with self.subTest(case):
                found = run(case)["findings"]
                shown = [(f["rule"], f["level"], f["subject"]) for f in found]
                self.assertEqual(levels(found), {r[:2] for r in rows}, shown)
                self.assertEqual(len(stored.merged(found)), len(rows), shown)
                for rule, level, name in rows:
                    self.assertTrue(any((f["rule"], f["level"]) == (rule, level) and name in f["subject"] for f in found),
                                    f"no {level} {rule} about {name}: {shown}")

    def test_removing_every_class_of_a_collection_is_a_check(self):
        for case, rows in LEVELS_ONLY.items():
            with self.subTest(case):
                found = run(case)["findings"]
                self.assertEqual(levels(found), set(rows))
                self.assertTrue(all("shelves" in f["subject"] for f in found))

    def test_renaming_a_class_under_the_default_name_renames_the_collection(self):
        for case in DEFAULT_RENAME:
            with self.subTest(case):
                got = levels(run(case)["findings"])
                self.assertIn(("M6", B), got)
                self.assertLessEqual(got, {("M6", B), ("M7", C)})


class MappingChanges(unittest.TestCase):
    def compare(self, before, after, language="kotlin", *, mapping_import="*"):
        imports = f"""package com.example.library
import org.springframework.data.annotation.Id
import org.springframework.data.mongodb.core.mapping.{mapping_import}
"""
        if language == "java":
            imports = "".join(f"{line};\n" for line in imports.splitlines())
        else:
            imports += "import example.mapping.StorageType\n"
        filename = "Book.java" if language == "java" else "Book.kt"
        with TemporaryDirectory() as directory:
            for name, code in (("before", before), ("after", after)):
                root = Path(directory, name)
                path = root / "src" / "main" / language / filename
                path.parent.mkdir(parents=True)
                path.write_text(imports + code, encoding="utf-8")
                (root / "build.gradle.kts").write_text(
                    'dependencies { implementation("org.springframework.data:spring-data-mongodb") }\n',
                    encoding="utf-8")
            return mongo.extract(DirPairSource(Path(directory, "before"), Path(directory, "after")))["findings"]

    def test_string_id_stops_converting_to_object_id(self):
        documents = {
            "java": '@Document("books") class Book {{ {} String id; }}',
            "kotlin": '@Document("books") data class Book({} val id: String)',
        }
        for language, document in documents.items():
            changes = [(before, "@MongoId") for before in ("@Id", "@MongoId(FieldType.OBJECT_ID)", "")]
            if language == "java":
                changes.append(("@Id", '@Id @Field("name")'))
            for before, after in changes:
                with self.subTest(language=language, before=before, after=after):
                    found = self.compare(document.format(before), document.format(after), language)
                    self.assertEqual([(f["rule"], f["level"], f["subject"]) for f in found],
                                     [("M4", B, "books._id")], found)

    def test_elasticsearch_field_does_not_change_mongo_id_conversion(self):
        document = '@Document("books") class Book {{ @Id {} String id; }}'
        imports = ("import org.springframework.data.elasticsearch.annotations.Field;\n"
                   "import org.springframework.data.elasticsearch.annotations.FieldType;\n")
        self.assertEqual(self.compare(document.format(""),
                                      imports + document.format("@Field(type = FieldType.Keyword)"), "java"), [])

    def test_field_target_type_changes_bson_type(self):
        document = '@Document("books") data class Book(@Field(targetType = {}) val price: java.math.BigDecimal)'
        for after, level in (("FieldType.STRING", B), ("StorageType.STRING", C)):
            with self.subTest(after=after):
                found = self.compare(document.format("FieldType.DECIMAL128"), document.format(after))
                self.assertEqual([(f["rule"], f["level"], f["subject"]) for f in found],
                                 [("M4", level, "books.price")], found)

    def test_kotlin_field_typealias_renames_the_stored_field(self):
        document = ('typealias Field = org.springframework.data.mongodb.core.mapping.Field\n'
                    '@Document("books") data class Book(@field:Field("{}") val title: String)')
        found = self.compare(document.format("old_name"), document.format("new_name"), mapping_import="Document")
        self.assertEqual([(f["rule"], f["level"], f["subject"]) for f in found],
                         [("M1", B, "books.old_name"), ("M2", B, "books.new_name")], found)

    def test_kotlin_qualified_field_typealias_resolves_to_its_target(self):
        renamed = [("M1", B, "books.old_name"), ("M2", B, "books.new_name")]
        for alias, target, expected in (
            ("Field", "org.springframework.data.mongodb.core.mapping.Field", renamed),
            ("StoredField", "org.springframework.data.mongodb.core.mapping.Field", renamed),
            ("Field", "org.springframework.data.elasticsearch.annotations.Field", []),
        ):
            with self.subTest(alias=alias, target=target):
                document = (f"typealias {alias} = {target}\n"
                            f'@Document("books") data class Book(@com.example.library.{alias}("{{}}") val title: String)')
                found = self.compare(document.format("old_name"), document.format("new_name"), mapping_import="Document")
                self.assertEqual([(f["rule"], f["level"], f["subject"]) for f in found], expected, found)

    def test_unresolved_field_import_renames_the_stored_field(self):
        document = ('import example.unknown.Field\n'
                    '@Document("books") data class Book(@Field("{}") val title: String)')
        found = self.compare(document.format("old_name"), document.format("new_name"), mapping_import="Document")
        self.assertEqual([(f["rule"], f["level"], f["subject"]) for f in found],
                         [("M1", B, "books.old_name"), ("M2", B, "books.new_name")], found)

    def test_equivalent_bson_mappings_have_no_findings(self):
        document = '@Document("books") data class Book({} val id: String, {} val title: String)'
        self.assertEqual(self.compare(document.format("@Id", ""),
                                      document.format("@MongoId(targetType = FieldType.OBJECT_ID)",
                                                      "@Field(targetType = FieldType.STRING)")), [])

    def test_same_line_helper_expression_leaves_document_at_top_level(self):
        document = '@Document("books") data class Book(val title: String)'
        for helper in ('class Helper { val cached = "x" }', 'class Helper { fun cached() = "x" }'):
            with self.subTest(helper=helper):
                self.assertEqual(self.compare(document, f"{helper}\n{document}"), [])


class Shape(unittest.TestCase):
    def test_ids_subjects_and_evidence_of_every_finding(self):
        for case in [*EXPECTED, *LEVELS_ONLY, *DEFAULT_RENAME]:
            with self.subTest(case):
                src = source(case)
                result = mongo.extract(src)
                self.assertEqual((result["name"], result["config"]), ("mongo", {}))
                for f in result["findings"]:
                    self.assertEqual(f["extractor"], "mongo")
                    self.assertRegex(f["id"], rf"^mongo:[^/]+/[^/]+/.*#{f['rule']}$")
                    self.assertTrue(f["evidence"], f["id"])
                    for e in f["evidence"]:
                        at = src.base_source() if e["side"] == "base" else src
                        self.assertIn(e["side"], ("base", "head"))
                        self.assertIn(e["path"], at.all_files())
                        self.assertTrue(1 <= e["line"] <= len(at.lines(e["path"])), e)

    def assert_ids_start(self, case, collection, root, field):
        ids = [f["id"] for f in run(case)["findings"]]
        pattern = rf"^mongo:{collection}/(?:[\w.]+\.)?{root}/.*{field}#"
        self.assertTrue(ids and all(re.search(pattern, i) for i in ids), ids)

    def test_the_id_holds_collection_root_class_and_field_path(self):
        self.assert_ids_start("nested-constant-kotlin", "bikes", "Bike", "colour")
        self.assert_ids_start("nested-constant-java", "bikes", "Bike", "colour")
        self.assert_ids_start("default-name-kotlin", "rentalStation", "RentalStation", "street")

    def test_a_bare_document_subtype_is_reported_under_the_root_that_holds_it(self):
        self.assert_ids_start("polymorphic-subtype-kotlin", "books", "Book", "photo")


class Unread(unittest.TestCase):
    def assert_limitation_names(self, case, *any_of):
        limits = run(case)["limitations"]
        self.assertTrue(any(name in text for text in limits for name in any_of), limits)

    def test_opaque_types_are_limitations(self):
        self.assert_limitation_names("opaque-map-kotlin", "attributes")
        self.assert_limitation_names("opaque-object-java", "payload")

    def test_an_unresolved_collection_name_is_a_limitation(self):
        self.assert_limitation_names("unresolved-name-kotlin", "Elsewhere.BOOKS")

    def test_changed_files_with_index_calls_or_raw_documents_are_not_checked(self):
        not_checked = run("index-ops-kotlin")["not_checked"]
        self.assertEqual({os.path.basename(n["path"]) for n in not_checked}, {"Setup.kt", "Raw.kt"})
        self.assertTrue(all(n["reason"] for n in not_checked))


    def test_code_in_other_languages_is_not_read(self):
        result = run("other-languages-kotlin")
        documents = mongo.snapshot(source("other-languages-kotlin"))["documents"]
        self.assertEqual((documents, result["limitations"], result["not_checked"]),
                         (["com.example.library.Book"], [mongo.OTHER_READERS], []))


class Applies(unittest.TestCase):
    def test_none_without_the_mongo_dependency(self):
        self.assertIsNone(run(NO_MONGO))


class Snapshot(unittest.TestCase):
    def test_documents_are_sorted_fully_qualified_names(self):
        got = mongo.snapshot(DirSource(side("shared-collection-kotlin", "after")))
        self.assertEqual(got["documents"], [f"com.example.library.{n}" for n in ("Loan", "LoanArchive", "LoanSummary")])
        self.assertIsInstance(got["limitations"], list)

    def test_a_bare_document_subtype_is_still_a_parsed_document(self):
        got = mongo.snapshot(DirSource(side("polymorphic-subtype-kotlin", "after")))
        self.assertEqual(got["documents"], ["com.example.library.Book", "com.example.library.DamagePenalty"])

    def test_look_alike_annotations_and_test_code_are_not_documents(self):
        got = mongo.snapshot(DirSource(side("ignored-code-kotlin", "after")))
        self.assertEqual(got["documents"], ["com.example.library.Book"])

    def test_the_order_files_are_listed_in_does_not_change_the_snapshot(self):
        for case in ("pure-move-kotlin", "nested-constant-java", "shared-collection-kotlin"):
            with self.subTest(case):
                after = side(case, "after")
                self.assertEqual(stored.canonical(mongo.snapshot(DirSource(after))),
                                 stored.canonical(mongo.snapshot(Reversed(after))))


if __name__ == "__main__":
    unittest.main()
