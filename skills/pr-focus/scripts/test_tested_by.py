"""Tests of tested_by.py, the tests that name an excerpted function for the "Tested by" section of a card, and of the file list
call_lines takes. The projects are written to a temporary directory. Run: python3 test_tested_by.py"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from callers import Callers      # noqa: E402
from helpers import MAX_HELPERS  # noqa: E402
from tested_by import MAX_CONTROLLER, MAX_DIRECT, MAX_THROUGH, MAX_WHOLE, TestedBy   # noqa: E402
from test_pr_focus import written  # noqa: E402

SVC = "src/main/java/com/acme/OrderService.java"
FLOW = "src/main/java/com/acme/OrderFlow.java"
CTL = "src/main/java/com/acme/OrderController.java"
SVC_TEST = "src/test/java/com/acme/OrderServiceTest.java"
FIELDS = "    OrderService orderService;\n    Archive archive;\n"

MAIN = {
    SVC: "package com.acme;\n\npublic class OrderService {\n    public void charge(int id) {\n        System.out.println(id);\n    }\n\n"
         "    private void hidden() {\n        System.out.println(1);\n    }\n}\n",
    FLOW: "package com.acme;\n\npublic class OrderFlow {\n    public void run(OrderService s) {\n        s.charge(1);\n    }\n}\n",
    CTL: "package com.acme;\n\npublic class OrderController {\n    @PostMapping(\"/orders\")\n    public void post(OrderFlow flow) {\n        flow.run(null);\n    }\n}\n",
}


def java_test(name, *methods, header="", extends="", fields=""):
    """A JUnit test class: each method is (name, body lines), written under @Test."""
    body = "\n".join(f"    @Test\n    void {m}() {{\n" + "".join(f"        {line}\n" for line in lines) + "    }\n" for m, lines in methods)
    return f"package com.acme;\n\n{header}public class {name}{' extends ' + extends if extends else ''} {{\n{fields}{body}}}\n"


class Scan(unittest.TestCase):
    def scan(self, files, path, sym, receiver=None, inferred=False, named=()):
        """(the TestedBy, the card of sym in path), the chain being what the page would show for the card."""
        src = written(self, files)
        self.callers = Callers(src)
        self.tested = TestedBy(self.callers)
        dl = next(i for i, t in enumerate(self.callers.lines(path), 1) if (m := self.callers.fun(path, t)) and m[1] == sym)
        end = self.callers.body_end(path, dl)
        chain = self.callers.inferred_for_excerpt(path, dl, end) if inferred else self.callers.for_excerpt(path, sym, dl, end, receiver=receiver)
        return self.tested.for_card(path, sym, dl, chain, receiver, named=named)

    def names(self, card, group=None):
        return [(self.tested.sites[k]["name"], g, via) for k, g, via in card["items"] if group in (None, g)]


class DirectTests(Scan):
    def test_a_test_method_that_calls_the_function_is_listed_as_direct_with_its_class_level_and_call_line(self):
        files = {**MAIN, SVC_TEST: java_test("OrderServiceTest", ("charges", ["new OrderService().charge(1);"]))}
        card = self.scan(files, SVC, "charge")
        self.assertEqual(self.names(card, "direct"), [("charges", "direct", None)])
        site = self.tested.sites[card["items"][0][0]]
        self.assertEqual((site["kind"], site["cls"], site["level"], site["path"], site["lines"]), ("test", "OrderServiceTest", "unit", SVC_TEST, [6]))
        self.assertEqual((card["total"], card["more"]), (1, 0))

    def test_a_test_that_names_a_function_of_another_class_is_not_listed(self):
        files = {**MAIN, SVC_TEST: java_test("OrderServiceTest", ("other", ["new Other().charge(1);", "int charged = 2;"]))}
        files["src/main/java/com/acme/Other.java"] = "package com.acme;\n\npublic class Other {\n    public void charge(int i) {\n    }\n}\n"
        card = self.scan(files, SVC, "charge")
        self.assertEqual(self.names(card, "direct"), [])

    def test_a_test_that_does_not_call_the_function_leaves_the_card_with_no_tests(self):
        files = {**MAIN, SVC_TEST: java_test("OrderServiceTest", ("unrelated", ["int x = 1;"]))}
        card = self.scan(files, SVC, "charge")
        self.assertEqual((card["items"], card["total"], card["more"], card["counts"], card["entry"]), ([], 0, 0, {}, False))

    def test_a_private_function_has_no_tests_even_when_a_test_names_it(self):
        files = {**MAIN, SVC_TEST: java_test("OrderServiceTest", ("hides", ["new OrderService().hidden();"]))}
        card = self.scan(files, SVC, "hidden")
        self.assertEqual((card["items"], card["total"]), ([], 0))

    def test_a_non_test_function_that_calls_it_and_no_test_calls_in_turn_is_not_listed(self):
        text = ("package com.acme;\n\npublic class OrderServiceTest {\n    void setUpOrders() {\n        new OrderService().charge(1);\n    }\n}\n")
        card = self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")
        self.assertEqual(card["total"], 0)

    def test_a_parameterized_repeated_and_factory_test_count_as_test_methods(self):
        marks = ["ParameterizedTest", "RepeatedTest(3)", "TestFactory"]
        for mark in marks:
            with self.subTest(mark=mark):
                text = f"package com.acme;\n\npublic class OrderServiceTest {{\n    @{mark}\n    void each() {{\n        new OrderService().charge(1);\n    }}\n}}\n"
                self.assertEqual(self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")["total"], 1)

    def test_a_method_of_a_nested_test_class_is_found_under_its_own_name(self):
        text = ("package com.acme;\n\npublic class OrderServiceTest {\n    @Nested\n    class WhenPaid {\n        @Test\n        void chargesOnce() {\n"
                "            new OrderService().charge(1);\n        }\n    }\n}\n")
        card = self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")
        self.assertEqual(self.names(card), [("chargesOnce", "direct", None)])

    def test_python_test_functions_are_found_by_their_test_prefix_and_other_functions_are_not(self):
        files = {"shop/orders.py": "def cancel(order):\n    return order\n",
                 "tests/test_orders.py": "from shop import orders\n\n\ndef test_cancel():\n    orders.cancel(1)\n\n\ndef make_order():\n    orders.cancel(2)\n"}
        card = self.scan(files, "shop/orders.py", "cancel")
        self.assertEqual(self.names(card), [("test_cancel", "direct", None)])


class Kotlin(Scan):
    def test_a_kotlin_test_named_in_backticks_is_found_under_its_sentence_and_a_plain_one_under_its_name(self):
        main = {"src/main/kotlin/com/acme/Billing.kt": "package com.acme\n\nclass Billing {\n    fun charge(id: Int) {\n        println(id)\n    }\n}\n"}
        test = ("package com.acme\n\nclass BillingTest {\n    @Test\n    fun `charges the order`() {\n        Billing().charge(1)\n    }\n\n"
                "    @Test\n    fun plain() {\n        Billing().charge(2)\n    }\n}\n")
        card = self.scan({**main, "src/test/kotlin/com/acme/BillingTest.kt": test}, "src/main/kotlin/com/acme/Billing.kt", "charge")
        self.assertEqual(sorted(n for n, _, _ in self.names(card)), ["charges the order", "plain"])


class Receiver(Scan):
    SAVE = {"src/main/java/com/acme/OrderService.java": "package com.acme;\n\npublic class OrderService {\n    public void save(int id) {\n    }\n}\n",
            "src/main/java/com/acme/Archive.java": "package com.acme;\n\npublic class Archive {\n    public void save(int id) {\n    }\n}\n"}
    TEST = java_test("OrderServiceTest", ("savesOrder", ["orderService.save(1);"]), ("savesArchive", ["archive.save(1);"]), fields=FIELDS)

    def test_an_ambiguous_name_matches_only_the_tests_whose_receiver_names_the_class(self):
        card = self.scan({**self.SAVE, SVC_TEST: self.TEST}, SVC, "save")
        self.assertEqual(self.names(card), [("savesOrder", "direct", None)])

    def test_the_ambiguity_is_judged_on_the_main_declarations_so_a_test_declaring_the_name_does_not_widen_it(self):
        only_one = {SVC: self.SAVE[SVC]}
        text = java_test("OrderServiceTest", ("savesOrder", ["orderService.save(1);"]), ("savesOther", ["somethingElse.save(1);"]), fields=FIELDS)
        self.assertEqual(self.names(self.scan({**only_one, SVC_TEST: text}, SVC, "save")), [("savesOrder", "direct", None), ("savesOther", "direct", None)])

    def test_a_receiver_pattern_of_the_card_applies_to_its_direct_tests(self):
        text = java_test("OrderServiceTest", ("viaGateway", ["gateway.save(1);"]), ("viaService", ["orderService.save(1);"]), fields=FIELDS)
        card = self.scan({**self.SAVE, SVC_TEST: text}, SVC, "save", receiver=r"\bgateway\.save\(")
        self.assertEqual(self.names(card), [("viaGateway", "direct", None)])


class Helpers(Scan):
    def test_a_private_helper_that_calls_it_leads_to_the_tests_that_call_the_helper(self):
        text = ("package com.acme;\n\npublic class OrderServiceTest {\n    private void pay() {\n        new OrderService().charge(1);\n    }\n\n"
                "    @Test\n    void paysThroughHelper() {\n        pay();\n    }\n\n    void notATest() {\n        pay();\n    }\n}\n")
        card = self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")
        self.assertEqual(self.names(card), [("paysThroughHelper", "direct", None)])
        self.assertEqual(self.tested.sites[card["items"][0][0]]["lines"], [10])

    def test_a_helper_in_another_file_is_not_followed(self):
        helper = "package com.acme;\n\npublic class Payments {\n    static void pay() {\n        new OrderService().charge(1);\n    }\n}\n"
        text = java_test("OrderServiceTest", ("paysThroughOtherFile", ["Payments.pay();"]))
        card = self.scan({**MAIN, "src/test/java/com/acme/Payments.java": helper, SVC_TEST: text}, SVC, "charge")
        self.assertEqual((card["items"], card["total"]), ([], 0))

    def test_a_helper_of_a_helper_is_not_followed(self):
        text = ("package com.acme;\n\npublic class OrderServiceTest {\n    private void inner() {\n        new OrderService().charge(1);\n    }\n\n"
                "    private void outer() {\n        inner();\n    }\n\n    @Test\n    void twoHops() {\n        outer();\n    }\n}\n")
        self.assertEqual(self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")["total"], 0)


class ListedHelpers(Scan):
    """The functions a test calls, listed under its row."""
    KT = "src/test/kotlin/com/acme/BillingTest.kt"
    PY = "tests/test_orders.py"

    def listed(self, files, method, path=SVC_TEST):
        """([(name, shows its code)], how many more) of the test `method` of path, listed as a named test so no scan is involved.
        A link is named with the type that holds it, as the page shows it."""
        self.tested = TestedBy(Callers(written(self, files)))
        card = self.tested.for_card(None, None, None, [], named=[dict(path=path, method=method)])
        site = self.tested.sites[card["items"][0][0]]
        rows = [(self.tested.helpers.found[k], here) for k, here in site["helpers"]]
        return [(h["name"] if here or not h["owner"] else f'{h["owner"]}.{h["name"]}', here) for h, here in rows], site["helpers_more"]

    def names_of(self, files, method, path=SVC_TEST):
        return [n for n, _ in self.listed(files, method, path)[0]]

    @staticmethod
    def java_class(*members, name="OrderServiceTest", header="", extends="", package="com.acme"):
        return (f"package {package};\n\n{header}public class {name}{' extends ' + extends if extends else ''} {{\n"
                + "\n".join(members) + "}\n")

    @staticmethod
    def method(name, *lines, mods="private void", test=False):
        head = "    @Test\n    void" if test else f"    {mods}"
        return f"{head} {name}() {{\n" + "".join(f"        {line}\n" for line in lines) + "    }\n"

    def test_helpers_come_in_call_order_and_then_those_they_call_each_once(self):
        m = self.method
        text = self.java_class(m("audit"), m("seed", "audit();"), m("pay", "audit();", "seed();"), m("open"),
                               m("flow", "pay();", "open();", "pay();", test=True))
        self.assertEqual(self.listed({**MAIN, SVC_TEST: text}, "flow"), ([("pay", True), ("open", True), ("audit", True), ("seed", True)], 0))

    def test_helpers_that_call_each_other_are_listed_once(self):
        m = self.method
        text = self.java_class(m("ping", "pong();"), m("pong", "ping();", "pong();"), m("loops", "ping();", test=True))
        self.assertEqual(self.names_of({**MAIN, SVC_TEST: text}, "loops"), ["ping", "pong"])

    def test_another_test_method_of_the_file_is_not_a_helper(self):
        m = self.method
        text = self.java_class(m("first", test=True), m("second", "first();", test=True))
        self.assertEqual(self.listed({**MAIN, SVC_TEST: text}, "second"), ([], 0))

    def test_library_calls_and_a_method_of_another_object_with_a_helper_name_show_nothing(self):
        m = self.method
        text = self.java_class(m("charge"), m("uses", "given().when().get();", "assertThat(1).isEqualTo(1);",
                                              "new OrderService().charge(1);", test=True))
        self.assertEqual(self.listed({**MAIN, SVC_TEST: text}, "uses"), ([], 0))

    def test_a_name_in_a_comment_or_a_string_is_not_a_call(self):
        m = self.method
        text = self.java_class(m("commented"), m("blocked"), m("quoted"), m("real"),
                               m("mentions", "// commented();", "/* blocked(); */", "/*", "   blocked();", "*/",
                                 'String s = "quoted()";', "real();", test=True))
        self.assertEqual(self.names_of({**MAIN, SVC_TEST: text}, "mentions"), ["real"])

    def test_a_kotlin_name_in_a_raw_string_is_not_a_call_and_the_closing_quotes_at_column_0_do_not_end_the_body(self):
        text = ('package com.acme\n\nclass BillingTest {\n    private fun quoted() = 1\n\n    private fun after() = 2\n\n'
                '    @Test\n    fun raw() {\n        val body = """\nquoted()\n""".trimIndent()\n        after()\n    }\n}\n')
        self.assertEqual(self.names_of({**MAIN, self.KT: text}, "raw", self.KT), ["after"])

    def test_a_python_name_in_a_comment_a_docstring_or_a_string_is_not_a_call(self):
        text = ('def commented():\n    pass\n\n\ndef documented():\n    pass\n\n\ndef real():\n    pass\n\n\n'
                'def test_mentions():\n    """documented() is not called."""\n    # commented()\n    s = "commented()"\n    real()\n')
        self.assertEqual(self.listed({self.PY: text}, "test_mentions", self.PY), ([("real", True)], 0))

    def test_kotlin_extension_functions_backticked_names_and_trailing_lambdas_are_listed(self):
        text = ("package com.acme\n\nclass BillingTest {\n    @Test\n    fun extends() {\n        order.paid()\n"
                "        `an open order`()\n        withClock { 1 }\n    }\n}\n\n"
                "private fun Order.paid() = copy(paid = true)\n\nprivate fun `an open order`() = Order()\n\n"
                "private fun withClock(block: () -> Int) = block()\n")
        self.assertEqual(self.names_of({**MAIN, self.KT: text}, "extends", self.KT), ["Order.paid", "an open order", "withClock"])

    def test_an_expression_body_helper_ends_before_the_closing_brace_of_its_class(self):
        text = ("package com.acme\n\nclass BillingTest {\n    @Test\n    fun uses() {\n        last()\n    }\n\n"
                "    private fun last() =\n        1\n}\n")
        self.assertEqual(self.names_of({**MAIN, self.KT: text}, "uses", self.KT), ["last"])
        (h,) = self.tested.helpers.found.values()
        self.assertEqual((h["start"], h["end"]), (9, 10))

    def test_the_list_is_capped_and_the_rest_counted(self):
        m = self.method
        n = MAX_HELPERS + 3
        text = self.java_class(*[m(f"h{i}") for i in range(n)], m("many", *[f"h{i}();" for i in range(n)], test=True))
        rows, more = self.listed({**MAIN, SVC_TEST: text}, "many")
        self.assertEqual(([name for name, _ in rows], more), ([f"h{i}" for i in range(MAX_HELPERS)], 3))

    BASE = "src/test/java/com/acme/BaseTest.java"
    FIXTURES_JAVA = "src/test/java/com/acme/OrderFixtures.java"

    def base(self, name="BaseTest", mods="protected void"):
        return self.java_class(self.method("seed", "deeper();", mods=mods), self.method("deeper", mods="protected void"), name=name)

    def test_a_helper_of_a_superclass_is_a_link_only_and_what_it_calls_is_not_followed(self):
        text = self.java_class(self.method("uses", "seed();", test=True), extends="BaseTest")
        self.assertEqual(self.listed({**MAIN, self.BASE: self.base(), SVC_TEST: text}, "uses"), ([("BaseTest.seed", False)], 0))

    def test_a_private_helper_of_another_test_file_is_left_out(self):
        text = self.java_class(self.method("uses", "seed();", test=True), extends="BaseTest")
        self.assertEqual(self.listed({**MAIN, self.BASE: self.base(mods="private void"), SVC_TEST: text}, "uses"), ([], 0))

    def test_a_name_declared_in_two_other_test_files_is_linked_only_where_the_call_leaves_one(self):
        others = {self.BASE: self.base(), self.FIXTURES_JAVA: self.base("OrderFixtures", "static void")}
        for label, extends, header, call, expected in (
                ("qualified", "", "", "OrderFixtures.seed();", [("OrderFixtures.seed", False)]),
                ("inherited", "BaseTest", "", "seed();", [("BaseTest.seed", False)]),
                ("static import", "", "import static com.acme.OrderFixtures.seed;\n\n", "seed();", [("OrderFixtures.seed", False)]),
                ("two supertypes", "BaseTest implements OrderFixtures", "", "seed();", []),
                ("unrelated", "", "", "seed();", [])):
            with self.subTest(label):
                text = self.java_class(self.method("uses", call, test=True), extends=extends, header=header)
                self.assertEqual(self.listed({**MAIN, **others, SVC_TEST: text}, "uses"), (expected, 0))

    def test_a_static_wildcard_import_links_the_helper_it_brings_in(self):
        fixtures = self.java_class(self.method("seed", mods="static void"), name="OrderFixtures", package="com.acme.fixtures")
        text = self.java_class(self.method("uses", "seed();", test=True), header="import static com.acme.fixtures.OrderFixtures.*;\n\n")
        files = {**MAIN, "src/test/java/com/acme/fixtures/OrderFixtures.java": fixtures, SVC_TEST: text}
        self.assertEqual(self.listed(files, "uses"), ([("OrderFixtures.seed", False)], 0))

    def test_a_package_wildcard_import_links_a_top_level_kotlin_helper(self):
        files = {**MAIN, "src/test/kotlin/com/acme/fixtures/FixturesTest.kt": "package com.acme.fixtures\n\nfun anOrder() = 1\n",
                 self.KT: "package com.acme\n\nimport com.acme.fixtures.*\n\nclass BillingTest {\n    @Test\n    fun uses() {\n        anOrder()\n    }\n}\n"}
        self.assertEqual(self.listed(files, "uses", self.KT), ([("anOrder", False)], 0))

    def test_a_python_helper_of_conftest_is_linked_when_imported(self):
        files = {"tests/conftest.py": "def make_order():\n    return 1\n",
                 self.PY: "from tests.conftest import make_order\n\n\ndef test_uses():\n    make_order()\n"}
        self.assertEqual(self.listed(files, "test_uses", self.PY), ([("make_order", False)], 0))

    def test_a_python_method_helper_and_the_one_it_calls_are_listed(self):
        text = ("class TestOrders:\n    def seed(self):\n        pass\n\n    def pay(self):\n        self.seed()\n\n"
                "    def test_pays(self):\n        self.pay()\n")
        self.assertEqual(self.listed({self.PY: text}, "test_pays", self.PY), ([("pay", True), ("seed", True)], 0))

    def test_a_test_the_scan_finds_gets_its_helpers(self):
        text = self.java_class(self.method("seed"), self.method("charges", "seed();", "new OrderService().charge(1);", test=True))
        card = self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")
        site = self.tested.sites[card["items"][0][0]]
        self.assertEqual([self.tested.helpers.found[k]["name"] for k, _ in site["helpers"]], ["seed"])

    COMMENTS = (("apostrophe", "/* the shop's order */"), ("url", "/* see http://shop.example/orders */"))

    def test_a_block_comment_on_one_line_with_an_apostrophe_or_a_url_hides_no_later_helper(self):
        # The comment sits below the test, so the test itself is still recognised
        for label, comment in self.COMMENTS:
            with self.subTest(label):
                text = self.java_class(self.method("uses", "seed();", test=True), f"    {comment}\n" + self.method("seed"))
                self.assertEqual(self.names_of({**MAIN, SVC_TEST: text}, "uses"), ["seed"])

    def test_a_block_comment_on_one_line_above_a_test_leaves_it_a_test(self):
        for label, comment in self.COMMENTS:
            with self.subTest(label):
                text = self.java_class(f"    {comment}\n" + self.method("charges", "new OrderService().charge(1);", test=True))
                self.assertEqual(self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")["total"], 1)


class ThroughACaller(Scan):
    def files(self, **tests):
        return {**MAIN, **{f"src/test/java/com/acme/{n}.java": t for n, t in tests.items()}}

    def test_a_test_of_a_caller_is_listed_through_that_caller(self):
        card = self.scan(self.files(OrderFlowTest=java_test("OrderFlowTest", ("runs", ["new OrderFlow().run(null);"]))), SVC, "charge")
        self.assertEqual(self.names(card), [("runs", "through", "OrderFlow.run")])

    def test_a_test_comes_under_the_nearest_function_of_the_chain_and_once(self):
        both = java_test("OrderFlowTest", ("runsAndPosts", ["new OrderFlow().run(null);", "new OrderController().post(null);"]))
        only_far = java_test("OrderControllerTest", ("posts", ["new OrderController().post(null);"]))
        card = self.scan(self.files(OrderFlowTest=both, OrderControllerTest=only_far), SVC, "charge")
        self.assertEqual(sorted(self.names(card)), [("posts", "through", "OrderController.post"), ("runsAndPosts", "through", "OrderFlow.run")])

    def test_the_nearest_caller_comes_first_in_the_list(self):
        far = java_test("AaaControllerTest", ("posts", ["new OrderController().post(null);"]))
        near = java_test("ZzzFlowTest", ("runs", ["new OrderFlow().run(null);"]))
        card = self.scan(self.files(AaaControllerTest=far, ZzzFlowTest=near), SVC, "charge")
        self.assertEqual([v for _, _, v in self.names(card)], ["OrderFlow.run", "OrderController.post"])

    def test_a_test_that_calls_the_function_itself_is_direct_and_not_listed_again_through_a_caller(self):
        text = java_test("OrderServiceTest", ("both", ["new OrderService().charge(1);", "new OrderFlow().run(null);"]))
        card = self.scan(self.files(OrderServiceTest=text), SVC, "charge")
        self.assertEqual(self.names(card), [("both", "direct", None)])

    def test_the_lines_of_a_test_are_those_that_call_the_function_it_is_listed_under(self):
        text = java_test("OrderFlowTest", ("runs", ["int a = 1;", "new OrderFlow().run(null);"]))
        card = self.scan(self.files(OrderFlowTest=text), SVC, "charge")
        self.assertEqual(self.tested.sites[card["items"][0][0]]["lines"], [7])

    def test_a_private_function_of_the_chain_adds_no_tests(self):
        flow = "package com.acme;\n\npublic class OrderFlow {\n    private void run(OrderService s) {\n        s.charge(1);\n    }\n}\n"
        text = java_test("OrderFlowTest", ("runs", ["new OrderFlow().run(null);"]))
        card = self.scan({**self.files(OrderFlowTest=text), FLOW: flow}, SVC, "charge")
        self.assertEqual(card["total"], 0)

    def test_a_caller_tree_over_forty_sites_is_dropped_and_leaves_no_through_entries_while_direct_ones_stay(self):
        main = {SVC: MAIN[SVC]}
        for i in range(10):
            body = "".join(f"    public void b{i}_{j}(Mid{i} m) {{\n        m.a{i}(1);\n    }}\n" for j in range(10))
            main[f"src/main/java/com/acme/Mid{i}.java"] = f"package com.acme;\n\npublic class Mid{i} {{\n    public void a{i}(int x) {{\n        new OrderService().charge(x);\n    }}\n}}\n"
            main[f"src/main/java/com/acme/Top{i}.java"] = f"package com.acme;\n\npublic class Top{i} {{\n{body}}}\n"
        tests = {"src/test/java/com/acme/Mid0Test.java": java_test("Mid0Test", ("callsMid", ["new Mid0().a0(1);"])),
                 SVC_TEST: java_test("OrderServiceTest", ("charges", ["new OrderService().charge(1);"]))}
        shown = self.scan({**main, **tests}, SVC, "charge", inferred=False)
        self.assertEqual(self.names(shown, "through"), [("callsMid", "through", "Mid0.a0")], "the same tree with no limit does have through entries")
        dropped = self.scan({**main, **tests}, SVC, "charge", inferred=True)
        self.assertEqual(self.names(dropped), [("charges", "direct", None)])


class Caps(Scan):
    def test_each_group_is_capped_and_the_totals_and_the_hidden_count_are_taken_before_the_caps(self):
        d, t = MAX_DIRECT + 2, MAX_THROUGH + 3
        direct = java_test("OrderServiceTest", *[(f"charges{i}", ["new OrderService().charge(1);"]) for i in range(d)])
        through = java_test("OrderFlowTest", *[(f"runs{i}", ["new OrderFlow().run(null);"]) for i in range(t)])
        files = {**MAIN, SVC_TEST: direct, "src/test/java/com/acme/OrderFlowTest.java": through}
        card = self.scan(files, SVC, "charge")
        groups = [g for _, g, _ in card["items"]]
        self.assertEqual((groups.count("direct"), groups.count("through")), (MAX_DIRECT, MAX_THROUGH))
        self.assertEqual((card["total"], card["more"]), (d + t, 2 + 3))
        self.assertEqual(sum(card["counts"].values()), d + t)

    def test_the_controller_group_is_capped_and_counted_in_the_total(self):
        n = MAX_CONTROLLER + 2
        files = dict(MAIN)
        for i in range(n):
            files[f"src/test/java/com/acme/Orders{i}ApiTest.java"] = java_test(f"Orders{i}ApiTest", ("posts", ["OrderController c = null;"]),
                                                                                header="import io.restassured.RestAssured;\n\n")
        card = self.scan(files, CTL, "post")
        self.assertEqual((len(card["items"]), card["total"], card["more"]), (MAX_CONTROLLER, n, 2))

    def test_with_exactly_the_cap_nothing_is_hidden(self):
        text = java_test("OrderServiceTest", *[(f"charges{i}", ["new OrderService().charge(1);"]) for i in range(MAX_DIRECT)])
        card = self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")
        self.assertEqual((len(card["items"]), card["total"], card["more"]), (MAX_DIRECT, MAX_DIRECT, 0))


class Levels(Scan):
    def test_a_test_gets_the_level_of_its_class_and_the_counts_are_by_level(self):
        calls = ["new OrderService().charge(1);"]
        files = {**MAIN,
                 "src/test/java/com/acme/AUnitTest.java": java_test("AUnitTest", ("u", calls)),
                 "src/test/java/com/acme/BServiceITest.java": java_test("BServiceITest", ("i", calls)),
                 "src/test/java/com/acme/CSpringTest.java": java_test("CSpringTest", ("s", calls), header="@SpringBootTest\n"),
                 "src/test/java/com/acme/DOrderRestTest.java": java_test("DOrderRestTest", ("a", calls), extends="OrderRestTest"),
                 "src/test/java/com/acme/ERestAssuredTest.java": java_test("ERestAssuredTest", ("r", calls), header="import io.restassured.RestAssured;\n\n")}
        card = self.scan(files, SVC, "charge")
        levels = {self.tested.sites[k]["name"]: self.tested.sites[k]["level"] for k, _, _ in card["items"]}
        self.assertEqual(levels, {"u": "unit", "i": "integration", "s": "integration", "a": "api", "r": "api"})
        self.assertEqual(card["counts"], {"unit": 1, "integration": 2, "api": 2})

    def test_tests_of_a_group_come_api_first_then_integration_then_unit(self):
        calls = ["new OrderService().charge(1);"]
        files = {**MAIN,
                 "src/test/java/com/acme/AUnitTest.java": java_test("AUnitTest", ("u", calls)),
                 "src/test/java/com/acme/BServiceITest.java": java_test("BServiceITest", ("i", calls)),
                 "src/test/java/com/acme/CApiTest.java": java_test("CApiTest", ("a", calls), header="import io.restassured.RestAssured;\n\n")}
        card = self.scan(files, SVC, "charge")
        self.assertEqual([n for n, _, _ in self.names(card)], ["a", "i", "u"])


class Controller(Scan):
    API = java_test("OrderControllerApiTest", ("posts", ["OrderController c = null;"]), header="import io.restassured.RestAssured;\n\n")
    UNIT = java_test("OrderControllerTest", ("posts", ["OrderController c = null;"]))

    def test_an_entry_point_lists_the_api_test_files_that_name_its_controller_class_as_file_sites(self):
        card = self.scan({**MAIN, "src/test/java/com/acme/OrderControllerApiTest.java": self.API}, CTL, "post")
        self.assertEqual([(g, via) for _, g, via in card["items"]], [("controller", None)])
        site = self.tested.sites[card["items"][0][0]]
        self.assertEqual((site["kind"], site["level"], site["name"], site["path"]), ("file", "api", "OrderControllerApiTest", "src/test/java/com/acme/OrderControllerApiTest.java"))
        self.assertTrue(card["entry"])

    def test_a_test_file_below_the_api_level_that_names_the_controller_is_not_listed(self):
        card = self.scan({**MAIN, "src/test/java/com/acme/OrderControllerTest.java": self.UNIT}, CTL, "post")
        self.assertEqual((card["items"], card["total"], card["entry"]), ([], 0, True))

    def test_the_controller_name_is_matched_as_a_whole_word(self):
        text = java_test("BigApiTest", ("posts", ["BigOrderControllerImpl c = null;"]), header="import io.restassured.RestAssured;\n\n")
        card = self.scan({**MAIN, "src/test/java/com/acme/BigApiTest.java": text}, CTL, "post")
        self.assertEqual(card["total"], 0)

    def test_a_function_that_is_no_entry_point_has_no_controller_group_even_when_an_api_test_names_its_class(self):
        api = java_test("OrderServiceApiTest", ("charges", ["OrderService s = null;"]), header="import io.restassured.RestAssured;\n\n")
        card = self.scan({**MAIN, "src/test/java/com/acme/OrderServiceApiTest.java": api}, SVC, "charge")
        self.assertEqual((card["items"], card["entry"]), ([], False))

    def test_an_api_test_that_calls_the_entry_function_is_direct_and_not_listed_again_as_the_controller(self):
        text = java_test("OrderControllerApiTest", ("posts", ["new OrderController().post(null);"]), header="import io.restassured.RestAssured;\n\n")
        card = self.scan({**MAIN, "src/test/java/com/acme/OrderControllerApiTest.java": text}, CTL, "post")
        self.assertEqual([(n, g) for n, g, _ in self.names(card)], [("posts", "direct")])


class WhatAShownSiteHolds(Scan):
    def test_a_site_key_names_the_file_the_function_line_and_the_first_call_line(self):
        card = self.scan({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("charges", ["int a = 1;", "new OrderService().charge(1);"]))}, SVC, "charge")
        self.assertEqual(card["items"][0][0], f"t:{SVC_TEST}:5:7")

    def test_only_the_sites_of_listed_tests_are_kept_and_the_ones_over_the_cap_stay_in_the_cache(self):
        n = MAX_DIRECT + 2
        text = java_test("OrderServiceTest", *[(f"charges{i}", ["new OrderService().charge(1);"]) for i in range(n)])
        self.scan({**MAIN, SVC_TEST: text}, SVC, "charge")
        self.assertEqual((len(self.tested.sites), len(self.tested.cache)), (MAX_DIRECT, n))

    def test_a_long_test_shows_only_the_lines_around_the_call_three_before_and_two_after(self):
        body = [f"int v{i} = {i};" for i in range(10)] + ["new OrderService().charge(1);"] + [f"int w{i} = {i};" for i in range(10)]
        card = self.scan({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("long", body))}, SVC, "charge")
        site = self.tested.sites[card["items"][0][0]]
        call = site["lines"][0]
        self.assertEqual((site["start"], site["end"]), (call - 3, call + 2))
        self.assertEqual(len(site["text"].splitlines()), 6)
        self.assertIn("charge(1)", site["text"])

    def test_an_excerpt_of_calls_far_apart_is_never_longer_than_twelve_lines(self):
        body = ["new OrderService().charge(1);"] + [f"int v{i} = {i};" for i in range(30)] + ["new OrderService().charge(2);"]
        card = self.scan({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("far", body))}, SVC, "charge")
        site = self.tested.sites[card["items"][0][0]]
        self.assertLessEqual(site["end"] - site["start"] + 1, 12)
        self.assertEqual(len(site["lines"]), 2)

    def test_the_entry_flag_is_set_on_an_entry_point_with_no_test_and_not_on_a_plain_function(self):
        self.assertTrue(self.scan(dict(MAIN), CTL, "post")["entry"])
        self.assertFalse(self.scan(dict(MAIN), SVC, "charge")["entry"])


class WholeMethod(Scan):
    """The `method` of a test site, the range a test row draws as its whole test: from its first annotation to its closing brace."""

    def site(self, files, path=SVC, sym="charge"):
        card = self.scan(files, path, sym)
        return self.tested.sites[card["items"][0][0]]

    def test_a_java_test_with_one_annotation_runs_from_the_annotation_to_the_closing_brace(self):
        site = self.site({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("charges", ["int a = 1;", "new OrderService().charge(1);"]))})
        self.assertEqual(site["method"], dict(fl=5, start=4, end=8, shown=8))

    def test_a_java_test_with_two_annotations_starts_at_the_first(self):
        text = ("package com.acme;\n\npublic class OrderServiceTest {\n    @Test\n    @DisplayName(\"charges\")\n    void charges() {\n"
                "        new OrderService().charge(1);\n    }\n}\n")
        site = self.site({**MAIN, SVC_TEST: text})
        self.assertEqual(site["method"], dict(fl=6, start=4, end=8, shown=8))

    def test_a_blank_or_other_line_above_the_annotation_is_not_part_of_the_method(self):
        text = ("package com.acme;\n\npublic class OrderServiceTest {\n    int x;\n\n    @Test\n    void charges() {\n"
                "        new OrderService().charge(1);\n    }\n}\n")
        self.assertEqual(self.site({**MAIN, SVC_TEST: text})["method"]["start"], 6)

    def test_a_kotlin_test_named_in_backticks_has_its_range(self):
        main = {"src/main/kotlin/com/acme/Billing.kt": "package com.acme\n\nclass Billing {\n    fun charge(id: Int) {\n        println(id)\n    }\n}\n"}
        test = "package com.acme\n\nclass BillingTest {\n    @Test\n    fun `charges the order`() {\n        Billing().charge(1)\n    }\n}\n"
        site = self.site({**main, "src/test/kotlin/com/acme/BillingTest.kt": test}, "src/main/kotlin/com/acme/Billing.kt")
        self.assertEqual(site["method"], dict(fl=5, start=4, end=7, shown=7))

    def test_a_python_test_runs_from_its_decorator_to_its_last_line(self):
        files = {"shop/orders.py": "def cancel(order):\n    return order\n",
                 "tests/test_orders.py": "from shop import orders\n\n\n@pytest.mark.slow\ndef test_cancel():\n    x = 1\n    orders.cancel(x)\n\n\ndef make_order():\n    pass\n"}
        site = self.site(files, "shop/orders.py", "cancel")
        self.assertEqual(site["method"], dict(fl=5, start=4, end=7, shown=7))

    def test_a_method_shorter_than_the_call_window_ends_at_its_own_closing_brace_not_after_it(self):
        site = self.site({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("charges", ["new OrderService().charge(1);"]))})
        self.assertEqual((site["end"], site["method"]["end"], site["method"]["shown"]), (7, 7, 7))

    def test_a_method_longer_than_the_cap_is_cut_at_the_cap_and_keeps_its_real_end(self):
        body = ["new OrderService().charge(1);"] + [f"int v{i} = {i};" for i in range(150)]
        m = self.site({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("long", body))})["method"]
        self.assertEqual((m["start"], m["shown"] - m["start"] + 1, m["end"]), (4, MAX_WHOLE, 4 + 1 + 1 + 151))

    def test_a_method_of_exactly_the_cap_is_not_cut(self):
        body = ["new OrderService().charge(1);"] + [f"int v{i} = {i};" for i in range(MAX_WHOLE - 4)]
        m = self.site({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("exact", body))})["method"]
        self.assertEqual((m["end"] - m["start"] + 1, m["shown"]), (MAX_WHOLE, m["end"]))

    def test_the_cut_never_hides_the_call_window_of_a_call_far_down_a_long_method(self):
        body = [f"int v{i} = {i};" for i in range(140)] + ["new OrderService().charge(1);"] + [f"int w{i} = {i};" for i in range(30)]
        site = self.site({**MAIN, SVC_TEST: java_test("OrderServiceTest", ("far", body))})
        m = site["method"]
        self.assertGreater(site["end"], m["start"] + MAX_WHOLE - 1)
        self.assertEqual(m["shown"], site["end"])
        self.assertLess(m["shown"], m["end"])

    def test_a_file_site_of_the_controller_group_has_no_method(self):
        api = java_test("OrderControllerApiTest", ("posts", ["OrderController c = null;"]), header="import io.restassured.RestAssured;\n\n")
        site = self.site({**MAIN, "src/test/java/com/acme/OrderControllerApiTest.java": api}, CTL, "post")
        self.assertEqual(site["kind"], "file")
        self.assertNotIn("method", site)


class Named(Scan):
    """The tests the content file names under `named_tests`, which check the code without calling it by name."""
    HTTP = "src/test/java/com/acme/OrderHttpTest.java"

    def http(self, *names, header="import io.restassured.RestAssured;\n\n"):
        return java_test("OrderHttpTest", *[(n, ["int status = 204;"]) for n in names], header=header)

    def named(self, *methods, path=None, **extra):
        return [dict(path=path or self.HTTP, method=m, **extra) for m in methods]

    def test_a_named_test_comes_first_with_its_how_and_adds_to_the_total_and_the_level_counts(self):
        files = {**MAIN, self.HTTP: self.http("chargesOverHttp"), SVC_TEST: java_test("OrderServiceTest", ("charges", ["new OrderService().charge(1);"]))}
        card = self.scan(files, SVC, "charge", named=self.named("chargesOverHttp", how="over HTTP"))
        self.assertEqual(self.names(card), [("chargesOverHttp", "named", "over HTTP"), ("charges", "direct", None)])
        self.assertEqual((card["total"], card["more"], card["counts"]), (2, 0, {"api": 1, "unit": 1}))
        site = self.tested.sites[card["items"][0][0]]
        self.assertEqual((site["kind"], site["lines"], site["method"]["fl"]), ("test", [], 7))

    def test_a_test_the_scan_shows_as_direct_keeps_that_row_and_is_not_listed_again_as_named(self):
        files = {**MAIN, SVC_TEST: java_test("OrderServiceTest", ("charges", ["new OrderService().charge(1);"]))}
        card = self.scan(files, SVC, "charge", named=self.named("charges", path=SVC_TEST, how="over HTTP"))
        self.assertEqual((self.names(card), card["total"], card["counts"]), ([("charges", "direct", None)], 1, {"unit": 1}))

    def test_a_test_the_scan_shows_through_a_caller_keeps_that_row_and_is_not_listed_again_as_named(self):
        path = "src/test/java/com/acme/OrderFlowTest.java"
        files = {**MAIN, path: java_test("OrderFlowTest", ("runs", ["new OrderFlow().run(null);"]))}
        card = self.scan(files, SVC, "charge", named=self.named("runs", path=path))
        self.assertEqual((self.names(card), card["total"]), ([("runs", "through", "OrderFlow.run")], 1))

    def test_a_named_test_that_the_direct_cap_hid_is_listed_once_first_and_counted_once(self):
        n = MAX_DIRECT + 2
        files = {**MAIN, SVC_TEST: java_test("OrderServiceTest", *[(f"charges{i}", ["new OrderService().charge(1);"]) for i in range(n)])}
        hidden = f"charges{n - 1}"
        card = self.scan(files, SVC, "charge", named=self.named(hidden, path=SVC_TEST))
        listed = [name for name, _, _ in self.names(card)]
        self.assertEqual((listed[0], listed.count(hidden), len(listed)), (hidden, 1, MAX_DIRECT + 1))
        self.assertEqual((card["total"], card["more"], card["counts"]), (n, n - MAX_DIRECT - 1, {"unit": n}))

    def test_a_test_named_twice_is_listed_and_counted_once(self):
        card = self.scan({**MAIN, self.HTTP: self.http("a")}, SVC, "charge", named=self.named("a", "a"))
        self.assertEqual(([name for name, _, _ in self.names(card)], card["total"]), (["a"], 1))

    def test_the_named_tests_are_not_capped(self):
        names = [f"t{i}" for i in range(MAX_DIRECT + 3)]
        card = self.scan({**MAIN, self.HTTP: self.http(*names)}, SVC, "charge", named=self.named(*names))
        self.assertEqual((len(card["items"]), card["total"], card["more"]), (len(names), len(names), 0))

    def test_a_private_function_has_no_scanned_tests_but_still_lists_the_named_ones(self):
        files = {**MAIN, self.HTTP: self.http("a"), SVC_TEST: java_test("OrderServiceTest", ("hides", ["new OrderService().hidden();"]))}
        card = self.scan(files, SVC, "hidden", named=self.named("a"))
        self.assertEqual([(n, g) for n, g, _ in self.names(card)], [("a", "named")])

    def test_without_a_symbol_no_scan_runs_and_the_named_tests_are_listed_alone(self):
        files = {**MAIN, self.HTTP: self.http("a"), SVC_TEST: java_test("OrderServiceTest", ("charges", ["new OrderService().charge(1);"]))}
        self.tested = TestedBy(Callers(written(self, files)))
        card = self.tested.for_card(None, None, None, [], named=self.named("a"))
        self.assertEqual(([(n, g) for n, g, _ in self.names(card)], card["total"], card["entry"]), ([("a", "named")], 1, False))

    def test_a_long_named_test_opens_on_its_first_twelve_lines_and_its_method_is_cut_at_the_cap(self):
        text = java_test("OrderHttpTest", ("long", [f"int v{i} = {i};" for i in range(150)]))
        card = self.scan({**MAIN, self.HTTP: text}, SVC, "charge", named=self.named("long"))
        site = self.tested.sites[card["items"][0][0]]
        self.assertEqual((site["start"], site["end"], site["lines"]), (4, 15, []))
        self.assertEqual(len(site["text"].splitlines()), 12)
        self.assertEqual(site["method"], dict(fl=5, start=4, end=4 + 1 + 150 + 1, shown=4 + MAX_WHOLE - 1))

    def test_a_backticked_kotlin_name_is_found_with_or_without_the_backticks_and_shown_without_them(self):
        path = "src/test/kotlin/com/acme/WidgetHttpTest.kt"
        files = {**MAIN, path: "package com.acme\n\nclass WidgetHttpTest {\n    @Test\n    fun `rejects an unknown widget`() {\n    }\n}\n"}
        for written_as in ("rejects an unknown widget", "`rejects an unknown widget`"):
            with self.subTest(written_as):
                card = self.scan(files, SVC, "charge", named=self.named(written_as, path=path))
                self.assertEqual([n for n, _, _ in self.names(card)], ["rejects an unknown widget"])

    def test_a_named_test_of_an_api_test_file_takes_the_place_of_its_names_the_controller_row(self):
        files = {**MAIN, self.HTTP: java_test("OrderHttpTest", ("posts", ["OrderController c = null;"]), header="import io.restassured.RestAssured;\n\n")}
        card = self.scan(files, CTL, "post", named=self.named("posts"))
        self.assertEqual([(n, g) for n, g, _ in self.names(card)], [("posts", "named")])
        self.assertEqual((card["total"], card["more"], card["counts"], card["entry"]), (1, 0, {"api": 1}, True))

    def test_line_picks_one_of_two_test_methods_with_the_same_name(self):
        text = ("package com.acme;\n\npublic class OrderHttpTest {\n    @Nested\n    class Paid {\n        @Test\n        void rejects() {\n        }\n    }\n\n"
                "    @Nested\n    class Unpaid {\n        @Test\n        void rejects() {\n        }\n    }\n}\n")
        card = self.scan({**MAIN, self.HTTP: text}, SVC, "charge", named=self.named("rejects", line=14))
        self.assertEqual([self.tested.sites[k]["method"]["fl"] for k, _, _ in card["items"]], [14])


class AnnotationBlocks(Scan):
    """An annotation whose arguments span lines, which puts the test mark any number of lines above the function it marks."""
    KT_MAIN = "src/main/kotlin/com/acme/Billing.kt"
    KT_TEST = "src/test/kotlin/com/acme/BillingTest.kt"
    KOTLIN = {KT_MAIN: "package com.acme\n\nclass Billing {\n    fun charge(id: String) {\n        println(id)\n    }\n}\n"}
    NAME = "throws for anything else"
    # Brackets inside strings and comments do not balance, and a blank line does not end the list
    VALUES = ['"a)",', '"(b",  // a comment with an unmatched [', "", '"]}",'] + [f'"v{i}",' for i in range(14)]

    def kotlin(self, values):
        listed = "".join(f"            {v}\n" for v in values)
        return ("package com.acme\n\nclass BillingTest {\n    @Test\n    fun before() {\n    }\n\n"
                "    @ParameterizedTest\n    @ValueSource(\n        strings = [\n" + listed + "        ]\n    )\n"
                f"    fun `{self.NAME}`(resources: String) {{\n        Billing().charge(resources)\n    }}\n}}\n")

    def java(self, values):
        listed = "".join(f"            {v}\n" for v in values)
        return ("package com.acme;\n\npublic class OrderServiceTest {\n    @Test\n    void before() {\n    }\n\n"
                "    @ParameterizedTest\n    @ValueSource(\n        strings = {\n" + listed + "        }\n    )\n"
                "    void chargesEach(String resources) {\n        new OrderService().charge(1);\n    }\n}\n")

    def cases(self):
        """(label, files, main file, test file, test name, test text) for a short and a long list in each language."""
        for size, values in (("short", ['"a",', '"",']), ("long", self.VALUES)):
            yield (f"kotlin {size}", {**self.KOTLIN, self.KT_TEST: self.kotlin(values)}, self.KT_MAIN, self.KT_TEST, self.NAME,
                   self.kotlin(values))
            yield f"java {size}", {**MAIN, SVC_TEST: self.java(values)}, SVC, SVC_TEST, "chargesEach", self.java(values)

    def line_of(self, text, part):
        return next(i for i, t in enumerate(text.splitlines(), 1) if part in t)

    def test_a_test_below_a_multi_line_annotation_is_listed_and_its_method_starts_at_the_first_annotation(self):
        for label, files, main, _, name, text in self.cases():
            with self.subTest(label):
                card = self.scan(files, main, "charge")
                self.assertEqual(self.names(card), [(name, "direct", None)])
                self.assertEqual(self.tested.sites[card["items"][0][0]]["method"]["start"], self.line_of(text, "@ParameterizedTest"))

    def test_named_tests_accepts_a_test_below_a_multi_line_annotation_and_its_excerpt_opens_on_the_first_annotation(self):
        for label, files, main, path, name, text in self.cases():
            with self.subTest(label):
                # No symbol, so no scan: the row is the named one and its excerpt is not cut around a call
                self.tested = TestedBy(Callers(written(self, files)))
                card = self.tested.for_card(None, None, None, [], named=[dict(path=path, method=name)])
                site = self.tested.sites[card["items"][0][0]]
                first = self.line_of(text, "@ParameterizedTest")
                self.assertEqual((site["name"], site["start"], site["text"].splitlines()[0]), (name, first, "    @ParameterizedTest"))

    def test_the_annotated_start_of_a_test_is_the_first_line_of_its_whole_annotation_block(self):
        for label, files, _, path, name, text in self.cases():
            with self.subTest(label):
                callers = Callers(written(self, files))
                fun_line = self.line_of(text, f" fun `{name}`" if path.endswith(".kt") else f" void {name}(")
                self.assertEqual(callers.annotated_start(path, fun_line), self.line_of(text, "@ParameterizedTest"))

    def test_a_callers_excerpt_opens_on_the_first_line_of_its_multi_line_annotation(self):
        job = ("package com.acme;\n\npublic class Job {\n    @Scheduled(\n        cron = \"0 0 * * * *\",\n"
               "        zone = \"Europe/Stockholm\"\n    )\n    public void tick(OrderService s) {\n        s.charge(1);\n    }\n}\n")
        callers = Callers(written(self, {SVC: MAIN[SVC], "src/main/java/com/acme/Job.java": job}))
        (key,) = callers.sites_for("charge", SVC, 4)
        self.assertEqual((callers.sites[key]["start"], callers.sites[key]["text"].splitlines()[0]), (4, "    @Scheduled("))

    def assert_not_a_test(self, path, text, helper):
        """The function on the line holding `helper` has no annotation: it is no test and it starts on its own line."""
        files = {path: text}
        callers = Callers(written(self, files))
        fun_line = self.line_of(text, helper)
        name = callers.fun(path, text.splitlines()[fun_line - 1])[1]
        self.assertFalse(TestedBy(callers).is_test_method(path, fun_line, name))
        self.assertEqual(callers.annotated_start(path, fun_line), fun_line)

    def test_a_helper_right_below_a_test_is_not_a_test(self):
        kotlin = self.kotlin(self.VALUES)[:-2] + "    private fun pay() {\n    }\n}\n"
        java = self.java(self.VALUES)[:-2] + "    private void pay() {\n    }\n}\n"
        for label, path, text, helper in (("kotlin", self.KT_TEST, kotlin, "fun pay("), ("java", SVC_TEST, java, "void pay(")):
            with self.subTest(label):
                self.assert_not_a_test(path, text, helper)

    def test_a_helper_right_below_a_test_written_on_its_annotation_line_is_not_a_test(self):
        for label, previous in (("one line", "    @Test fun first() = check()\n"),
                                ("body over lines", "    @Test fun first() = check(\n        1,\n    )\n")):
            with self.subTest(label):
                text = f"package com.acme\n\nclass BillingTest {{\n{previous}    fun pay() {{\n    }}\n}}\n"
                self.assert_not_a_test(self.KT_TEST, text, "fun pay(")

    def test_an_ordinary_multi_line_call_above_a_function_is_not_an_annotation(self):
        kt, java = "package com.acme\n\nclass BillingTest {\n", "package com.acme;\n\npublic class OrderServiceTest {\n"
        cases = (
            ("kotlin )", self.KT_TEST, kt + '    val marks = listOf(\n        "@Test",\n    )\n    fun pay() {\n    }\n}\n', "fun pay("),
            ("kotlin ]", self.KT_TEST, kt + '    val first = registry[\n        "@Test"\n    ]\n    fun pay() {\n    }\n}\n', "fun pay("),
            ("java )", SVC_TEST, java + '    List<String> marks = List.of(\n        "@Test"\n    );\n    void pay() {\n    }\n}\n', "void pay("),
        )
        for label, path, text, helper in cases:
            with self.subTest(label):
                self.assert_not_a_test(path, text, helper)


class FilesOfCallLines(unittest.TestCase):
    def test_without_files_the_main_code_is_searched_as_before_and_a_test_is_never_a_caller(self):
        src = written(self, {**MAIN, SVC_TEST: java_test("OrderServiceTest", ("charges", ["new OrderService().charge(1);"]))})
        c = Callers(src)
        got = c.call_lines("charge", SVC, 4)
        self.assertEqual(got, [(FLOW, 5)])
        self.assertEqual(c.call_lines("charge", SVC, 4, files=None), got)

    def test_files_replace_the_files_searched_and_the_main_declarations_still_decide_ambiguity(self):
        main = {SVC: "package com.acme;\n\npublic class OrderService {\n    public void save(int id) {\n    }\n}\n",
                "src/main/java/com/acme/Archive.java": "package com.acme;\n\npublic class Archive {\n    public void save(int id) {\n    }\n}\n"}
        test = java_test("OrderServiceTest", ("a", ["orderService.save(1);"]), ("b", ["archive.save(1);"]), fields=FIELDS)
        c = Callers(written(self, {**main, SVC_TEST: test}))
        self.assertEqual(c.call_lines("save", SVC, 4, files=[SVC_TEST]), [(SVC_TEST, 8)])


if __name__ == "__main__":
    unittest.main()
