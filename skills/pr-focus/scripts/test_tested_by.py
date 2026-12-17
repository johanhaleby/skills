"""Tests of tested_by.py, the tests that name an excerpted function for the "Tested by" section of a card, and of the file list
call_lines takes. The projects are written to a temporary directory. Run: python3 test_tested_by.py"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from callers import Callers      # noqa: E402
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
    def scan(self, files, path, sym, receiver=None, inferred=False):
        """(the TestedBy, the card of sym in path), the chain being what the page would show for the card."""
        src = written(self, files)
        self.callers = Callers(src)
        self.tested = TestedBy(self.callers)
        dl = next(i for i, t in enumerate(self.callers.lines(path), 1) if (m := self.callers.fun(path, t)) and m[1] == sym)
        end = self.callers.body_end(path, dl)
        chain = self.callers.inferred_for_excerpt(path, dl, end) if inferred else self.callers.for_excerpt(path, sym, dl, end, receiver=receiver)
        return self.tested.for_card(path, sym, dl, chain, receiver)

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
