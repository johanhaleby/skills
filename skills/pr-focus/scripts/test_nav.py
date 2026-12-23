"""Tests of Cmd+click to a declaration: the resolver (nav.py), the files build.py embeds for it, and the page's jumps, run by the
real page in jsdom (nav_harness.js, jsdom comes from `npm ci`). Run: python3 test_nav.py"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build  # noqa: E402
import facts  # noqa: E402
import nav  # noqa: E402
from source import DirSource  # noqa: E402
from test_pr_focus import FIXTURES, written  # noqa: E402

DIR = "src/main/kotlin/com/acme/"


def kt(body, package="com.acme", imports=()):
    return f"package {package}\n\n" + "".join(f"import {i}\n" for i in imports) + body


def jv(body, package="com.acme", imports=()):
    return f"package {package};\n\n" + "".join(f"import {i};\n" for i in imports) + body


class Resolver(unittest.TestCase):
    """A use is written as (the text of its line, the name). A link is the declaration's (file name, text of its first line)."""

    def resolve(self, files, path):
        files = {(p if "/" in p else DIR + p): t for p, t in files.items()}
        path = path if "/" in path else DIR + path
        src = written(self, files)
        found, self.left = nav.Index(src).uses(path)
        lines = src.lines(path)
        out = {}
        for line, col, size, (to, first, last) in found:
            text = lines[line - 1].strip()
            self.assertLessEqual(first, last)
            out.setdefault((text, text[col:col + size]), []).append((os.path.basename(to), src.lines(to)[first - 1].strip()))
        return out

    def assertLinks(self, links, line, name, file, declaration):
        self.assertIn((line, name), links, sorted(links))
        self.assertEqual(sorted(set(links[(line, name)])), [(file, declaration)])

    def assertNoLink(self, links, line, name, files=None):
        self.assertNotIn((line, name), links, links.get((line, name)))


class Types(Resolver):
    def test_a_type_and_a_constructor_link_within_the_package(self):
        links = self.resolve({
            "Order.kt": kt("class Order(val id: String)\n"),
            "Use.kt": kt("fun make(): Order {\n    return Order(\"1\")\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "fun make(): Order {", "Order", "Order.kt", "class Order(val id: String)")
        self.assertLinks(links, "return Order(\"1\")", "Order", "Order.kt", "class Order(val id: String)")

    def test_an_imported_type_links_and_one_of_another_package_without_an_import_does_not(self):
        links = self.resolve({
            "Order.kt": kt("class Order\n", "com.acme.model"),
            "Invoice.kt": kt("class Invoice\n", "com.acme.model"),
            "Use.kt": kt("fun a(o: Order) {}\nfun b(i: Invoice) {}\n", imports=["com.acme.model.Order"]),
        }, "Use.kt")
        self.assertLinks(links, "fun a(o: Order) {}", "Order", "Order.kt", "class Order")
        self.assertNoLink(links, "fun b(i: Invoice) {}", "Invoice")

    def test_an_import_of_a_library_type_beats_a_project_type_of_the_same_name(self):
        links = self.resolve({
            "Order.kt": kt("class Order\n"),
            "Money.kt": kt("class Money\n"),
            "Use.kt": kt("fun a(o: Order, m: Money) {}\n", imports=["org.library.Order"]),
        }, "Use.kt")
        line = "fun a(o: Order, m: Money) {}"
        self.assertLinks(links, line, "Money", "Money.kt", "class Money")
        self.assertNoLink(links, line, "Order")

    def test_two_wildcard_imports_offering_the_same_type_link_nothing(self):
        links = self.resolve({
            "a/Order.kt": kt("class Order\nclass OnlyHere\n", "com.acme.a"),
            "b/Order.kt": kt("class Order\n", "com.acme.b"),
            "Use.kt": kt("fun f(o: Order, x: OnlyHere) {}\n", imports=["com.acme.a.*", "com.acme.b.*"]),
        }, "Use.kt")
        line = "fun f(o: Order, x: OnlyHere) {}"
        self.assertLinks(links, line, "OnlyHere", "Order.kt", "class OnlyHere")
        self.assertNoLink(links, line, "Order")


class PlainCalls(Resolver):
    def test_a_function_of_a_package_that_is_not_imported_does_not_compete(self):
        links = self.resolve({
            "Other.kt": kt("fun format(s: String) = s\n", "com.acme.other"),
            "Use.kt": kt("fun format(s: String) = s\nfun run() {\n    format(\"a\")\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "format(\"a\")", "format", "Use.kt", "fun format(s: String) = s")

    def test_a_visible_top_level_function_links_and_an_unimported_one_does_not(self):
        links = self.resolve({
            "Helpers.kt": kt("fun near() {}\n"),
            "Far.kt": kt("fun imported() {}\nfun unimported() {}\n", "com.acme.far"),
            "Use.kt": kt("fun run() {\n    near()\n    imported()\n    unimported()\n}\n", imports=["com.acme.far.imported"]),
        }, "Use.kt")
        self.assertLinks(links, "near()", "near", "Helpers.kt", "fun near() {}")
        self.assertLinks(links, "imported()", "imported", "Far.kt", "fun imported() {}")
        self.assertNoLink(links, "unimported()", "unimported")

    def test_an_inherited_function_links_and_a_member_of_an_unrelated_class_does_not(self):
        links = self.resolve({
            "Base.kt": kt("open class Base {\n    fun audit() {}\n    private fun secret() {}\n}\n"),
            "Other.kt": kt("class Other {\n    fun purge() {}\n}\n"),
            "Use.kt": kt("class Use : Base() {\n    fun run() {\n        audit()\n        purge()\n        secret()\n    }\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "audit()", "audit", "Base.kt", "fun audit() {}")
        self.assertNoLink(links, "purge()", "purge")
        self.assertNoLink(links, "secret()", "secret")

    def test_overloads_of_one_type_count_as_the_first(self):
        links = self.resolve({
            "Gate.kt": kt("class Gate {\n    fun raise(a: Int) {}\n    fun raise(a: Int, b: Int) {}\n}\n"),
            "Use.kt": kt("fun run(gate: Gate) {\n    gate.raise(1, 2)\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "gate.raise(1, 2)", "raise", "Gate.kt", "fun raise(a: Int) {}")

    def test_a_function_named_with_a_soft_keyword_links(self):
        names = ("get", "set", "open", "record", "data")
        links = self.resolve({
            "Store.kt": kt("class Store {\n" + "".join(f"    fun {n}() {{}}\n" for n in names) + "}\n"),
            "Use.kt": kt("fun run(store: Store) {\n" + "".join(f"    store.{n}()\n" for n in names) + "}\n"),
        }, "Use.kt")
        for n in names:
            with self.subTest(name=n):
                self.assertLinks(links, f"store.{n}()", n, "Store.kt", f"fun {n}() {{}}")

    def test_two_candidates_link_nothing_and_are_counted_as_left_out(self):
        links = self.resolve({
            "A.kt": kt("fun ship() {}\nfun single() {}\n"),
            "B.kt": kt("fun ship() {}\n"),
            "Use.kt": kt("fun run() {\n    single()\n    ship()\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "single()", "single", "A.kt", "fun single() {}")
        self.assertNoLink(links, "ship()", "ship")
        self.assertGreaterEqual(self.left, 1)


class MoreThanOneScope(Resolver):
    """A name declared in two places the call can see gets no link, since the scan does not resolve overloads."""
    FIXTURE = kt("object PlacedOrderFixture {\n    fun placedOrder(customer: String = \"\", gift: Boolean = false) = 1\n}\n", "com.acme.fixture")
    HELPER = "private fun placedOrder(vararg items: String, paid: Boolean = true): Int {"

    def test_a_helper_calling_an_imported_function_of_its_own_name_does_not_link_to_itself(self):
        links = self.resolve({
            "fixture/PlacedOrderFixture.kt": self.FIXTURE,
            "RestTest.kt": kt("class RestTest {\n    " + self.HELPER + "\n        return placedOrder(customer = \"a\", gift = true)\n    }\n}\n",
                              imports=["com.acme.fixture.PlacedOrderFixture.placedOrder"]),
        }, "RestTest.kt")
        # The arguments name only the fixture's parameters, so no link and a link to the fixture are both right
        found = set(links.get(('return placedOrder(customer = "a", gift = true)', "placedOrder"), []))
        self.assertLessEqual(found, {("PlacedOrderFixture.kt", 'fun placedOrder(customer: String = "", gift: Boolean = false) = 1')})

    def test_a_name_in_two_visible_scopes_links_nothing(self):
        far = {"far/Far.kt": kt("fun send(x: String = \"\") {}\n", "com.acme.far")}
        member = "    fun send(vararg x: Int) {}\n"
        cases = {
            "member and import": (far, kt("class Use {\n" + member + "    fun run() {\n        send()\n    }\n}\n",
                                          imports=["com.acme.far.send"])),
            "member and top level of the file": ({}, kt("fun send(x: String = \"\") {}\nclass Use {\n" + member +
                                                        "    fun run() {\n        send()\n    }\n}\n")),
            "member and same package": ({"Near.kt": kt("fun send(x: String = \"\") {}\n")},
                                        kt("class Use {\n" + member + "    fun run() {\n        send()\n    }\n}\n")),
            "member and outer type": ({}, kt("class Outer {\n    fun send(x: String = \"\") {}\n    inner class Use {\n    " + member +
                                             "        fun run() {\n        send()\n        }\n    }\n}\n")),
            "local and member": ({}, kt("class Use {\n" + member + "    fun run() {\n        fun send(x: String = \"\") {}\n"
                                        "        send()\n    }\n}\n")),
            "file and import": (far, kt("fun send(vararg x: Int) {}\nfun run() {\n    send()\n}\n", imports=["com.acme.far.send"])),
            "import and same package": ({**far, "Near.kt": kt("fun send(vararg x: Int) {}\n")},
                                        kt("fun run() {\n    send()\n}\n", imports=["com.acme.far.send"])),
            "member and extension of this": ({"Ext.kt": kt("fun Use.send(x: String = \"\") {}\n")},
                                             kt("class Use {\n" + member + "    fun run() {\n        send()\n    }\n}\n")),
        }
        for case, (others, use) in cases.items():
            with self.subTest(case=case):
                links = self.resolve({**others, "Use.kt": use}, "Use.kt")
                self.assertNoLink(links, "send()", "send")

    def test_a_member_and_a_visible_extension_of_one_name_link_nothing_on_a_value(self):
        links = self.resolve({
            "Service.kt": kt("class Service {\n    fun retry(times: Int = 1) {}\n    fun stop() {}\n}\n"),
            "Ext.kt": kt("fun Service.retry(times: Int = 1, delay: Int = 0) {}\n"),
            "Use.kt": kt("fun run(s: Service) {\n    s.retry()\n    s.stop()\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "s.stop()", "stop", "Service.kt", "fun stop() {}")
        self.assertNoLink(links, "s.retry()", "retry")

    def test_overloads_split_between_a_type_and_its_supertype_link_nothing_and_an_override_links_the_nearest(self):
        links = self.resolve({
            "Base.kt": kt("open class Base {\n    fun send(a: String) {}\n    open fun close(a: Int) {}\n}\n"),
            "Sub.kt": kt("class Sub : Base() {\n    fun send(a: Int) {}\n    override fun close(a: Int) {}\n"
                         "    fun own() {\n        send(load())\n        close(2)\n    }\n}\n"),
            "Use.kt": kt("fun run(sub: Sub) {\n    sub.send(load())\n    sub.close(1)\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "sub.close(1)", "close", "Sub.kt", "override fun close(a: Int) {}")
        self.assertNoLink(links, "sub.send(load())", "send")
        inside = self.resolve({
            "Base.kt": kt("open class Base {\n    fun send(a: String) {}\n    open fun close(a: Int) {}\n}\n"),
            "Sub.kt": kt("class Sub : Base() {\n    fun send(a: Int) {}\n    override fun close(a: Int) {}\n"
                         "    fun own() {\n        send(load())\n        close(2)\n    }\n}\n"),
        }, "Sub.kt")
        self.assertLinks(inside, "close(2)", "close", "Sub.kt", "override fun close(a: Int) {}")
        self.assertNoLink(inside, "send(load())", "send")

    def test_java_overloads_split_over_a_supertype_link_nothing_and_an_override_links_the_nearest(self):
        links = self.resolve({
            "Base.java": jv("public class Base {\n    public void send(String a) {}\n    public void close(int a) {}\n}\n"),
            "Sub.java": jv("public class Sub extends Base {\n    public void send(int a) {}\n    @Override\n"
                           "    public void close(int a) {}\n}\n"),
            "Use.java": jv("public class Use {\n    void run(Sub sub) {\n        sub.send(load());\n        sub.close(1);\n    }\n}\n"),
        }, "Use.java")
        self.assertLinks(links, "sub.close(1);", "close", "Sub.java", "public void close(int a) {}")
        self.assertNoLink(links, "sub.send(load());", "send")


class CallsOnAValue(Resolver):
    SERVICE = kt("class Service {\n    fun cancel() {}\n    companion object {\n        fun create() = Service()\n    }\n}\n"
                 "object Registry {\n    fun find() {}\n}\n")
    CANCEL = "fun cancel() {}"

    def call(self, body, line, name="cancel", **extra):
        links = self.resolve({"Service.kt": self.SERVICE, "Use.kt": kt(body), **extra}, "Use.kt")
        return links, (line, name)

    def linked(self, body, line, name="cancel", declaration=CANCEL, file="Service.kt", **extra):
        links, _ = self.call(body, line, name, **extra)
        self.assertLinks(links, line, name, file, declaration)

    def unlinked(self, body, line, name="cancel", **extra):
        links, _ = self.call(body, line, name, **extra)
        self.assertNoLink(links, line, name)

    def test_an_object_and_a_companion_prove_the_receiver(self):
        self.linked("fun run() {\n    Registry.find()\n}\n", "Registry.find()", "find", "fun find() {}")
        self.linked("fun run() {\n    Service.create()\n}\n", "Service.create()", "create", "fun create() = Service()")
        self.unlinked("fun run() {\n    Registry.cancel()\n}\n", "Registry.cancel()")

    def test_a_property_type_proves_the_receiver_and_a_library_property_type_does_not(self):
        self.linked("class Use(private val s: Service) {\n    fun run() {\n        s.cancel()\n    }\n}\n", "s.cancel()")
        self.linked("class Use {\n    lateinit var s: Service\n    fun run() {\n        s.cancel()\n    }\n}\n", "s.cancel()")
        self.unlinked("class Use(private val s: Job) {\n    fun run() {\n        s.cancel()\n    }\n}\n", "s.cancel()")

    def test_a_parameter_type_proves_the_receiver(self):
        self.linked("fun run(s: Service?) {\n    s?.cancel()\n}\n", "s?.cancel()")
        self.unlinked("fun run(s: Job) {\n    s.cancel()\n}\n", "s.cancel()")

    def test_a_declared_or_constructed_local_proves_the_receiver(self):
        self.linked("fun run() {\n    val s: Service = load()\n    s.cancel()\n}\n", "s.cancel()")
        self.linked("fun run() {\n    val s = Service()\n    s.cancel()\n}\n", "s.cancel()")
        self.unlinked("fun run() {\n    val s = load()\n    s.cancel()\n}\n", "s.cancel()")

    def test_a_locals_type_does_not_reach_a_name_of_another_function(self):
        body = "fun a() {\n    val s = Service()\n    s.cancel()\n}\nfun b() {\n    s.cancel() // other\n}\n"
        links, _ = self.call(body, "s.cancel()")
        self.assertLinks(links, "s.cancel()", "cancel", "Service.kt", self.CANCEL)
        self.assertNoLink(links, "s.cancel() // other", "cancel")

    def test_an_unknown_receiver_gets_nothing(self):
        self.unlinked("fun run() {\n    load().cancel()\n}\n", "load().cancel()")
        self.unlinked("fun run() {\n    mystery.cancel()\n}\n", "mystery.cancel()")

    def test_this_means_the_enclosing_type(self):
        body = "class Use {\n    fun own() {}\n    fun run() {\n        this.own()\n        this.cancel()\n    }\n}\n"
        self.linked(body, "this.own()", "own", "fun own() {}", "Use.kt")
        self.unlinked(body, "this.cancel()")

    def test_a_visible_extension_links_and_one_of_an_unimported_package_does_not(self):
        ext = {"Ext.kt": kt("fun Service.retry() {}\n"), "Far.kt": kt("fun Service.abort() {}\n", "com.acme.far")}
        body = "fun run(s: Service) {\n    s.retry()\n    s.abort()\n}\n"
        self.linked(body, "s.retry()", "retry", "fun Service.retry() {}", "Ext.kt", **ext)
        self.unlinked(body, "s.abort()", "abort", **ext)

    def test_a_call_through_an_interface_goes_to_the_interface(self):
        links = self.resolve({
            "Port.kt": kt("interface Port {\n    fun charge()\n}\n"),
            "Adapter.kt": kt("class Adapter : Port {\n    override fun charge() {}\n}\n"),
            "Use.kt": kt("fun run(port: Port, adapter: Adapter) {\n    port.charge()\n    adapter.charge()\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "port.charge()", "charge", "Port.kt", "fun charge()")
        self.assertLinks(links, "adapter.charge()", "charge", "Adapter.kt", "override fun charge() {}")


class CommentsStringsAndValues(Resolver):
    def test_names_in_comments_and_strings_get_nothing_and_code_in_a_template_links(self):
        use = kt('fun run(order: Order) {\n    // Order.close()\n    /* Order order.close() */\n    val a = "Order order.close()"\n'
                 '    val b = """\n        Order.close()\n    """\n    val c = "closed ${order.close()}"\n    order.close()\n}\n')
        links = self.resolve({"Order.kt": kt("class Order {\n    fun close() = 1\n}\n"), "Use.kt": use}, "Use.kt")
        for line in ("// Order.close()", "/* Order order.close() */", 'val a = "Order order.close()"', "Order.close()"):
            for name in ("Order", "close"):
                self.assertNoLink(links, line, name)
        self.assertLinks(links, 'val c = "closed ${order.close()}"', "close", "Order.kt", "fun close() = 1")
        self.assertLinks(links, "order.close()", "close", "Order.kt", "fun close() = 1")

    def test_properties_and_variables_never_link(self):
        links = self.resolve({
            "Order.kt": kt("class Order {\n    val total = 1\n    fun size() = 2\n}\nval limit = 3\nfun count() = 4\n"),
            "Use.kt": kt("fun run(order: Order) {\n    val count = limit\n    println(order.total)\n    println(count)\n    order.size()\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "order.size()", "size", "Order.kt", "fun size() = 2")
        for line, name in (("val count = limit", "limit"), ("val count = limit", "count"), ("println(order.total)", "total"),
                           ("println(order.total)", "order"), ("println(count)", "count")):
            self.assertNoLink(links, line, name)


    def test_a_property_accessor_is_no_call_to_a_function_named_get_or_set(self):
        links = self.resolve({"Use.kt": kt(
            "class Use {\n    fun get() = 1\n    fun set(value: Int) {}\n\n"
            "    var a: Int = 0\n        get() = field\n        set(value) {\n            field = value\n        }\n\n"
            "    var b: Int = 0\n        private set(value) { field = value }\n\n"
            "    val c: Int get() = 2\n\n"
            "    fun run() {\n        get()\n        set(3)\n    }\n}\n")}, "Use.kt")
        self.assertLinks(links, "get()", "get", "Use.kt", "fun get() = 1")
        self.assertLinks(links, "set(3)", "set", "Use.kt", "fun set(value: Int) {}")
        for line, name in (("get() = field", "get"), ("set(value) {", "set"), ("private set(value) { field = value }", "set"),
                           ("val c: Int get() = 2", "get")):
            self.assertNoLink(links, line, name)


class NeedsTheReceiverType(Resolver):
    """Names a project class also declares, called on something that is not that class."""

    def test_contains_on_a_collection_property_is_not_the_projects_contains(self):
        links = self.resolve({
            "Zone.kt": kt("class Zone {\n    fun contains(id: String) = true\n}\n"),
            "Use.kt": kt("class Use(private val ids: Set<String>, private val zone: Zone) {\n    private val more = listOf(\"a\")\n"
                         "    fun run(id: String) {\n        ids.contains(id)\n        more.contains(id)\n        zone.contains(id)\n    }\n}\n"),
        }, "Use.kt")
        self.assertLinks(links, "zone.contains(id)", "contains", "Zone.kt", "fun contains(id: String) = true")
        self.assertNoLink(links, "ids.contains(id)", "contains")
        self.assertNoLink(links, "more.contains(id)", "contains")

    def test_a_method_of_a_library_request_is_not_the_wrappers(self):
        links = self.resolve({
            "Wrapper.kt": kt("class Wrapper(r: HttpServletRequest) : HttpServletRequestWrapper(r) {\n"
                             "    override fun getParameterValues(name: String) = null\n}\n",
                             imports=["jakarta.servlet.http.HttpServletRequest", "jakarta.servlet.http.HttpServletRequestWrapper"]),
            "Use.kt": kt("fun run(request: HttpServletRequest, wrapped: Wrapper) {\n    request.getParameterValues(\"a\")\n"
                         "    wrapped.getParameterValues(\"b\")\n}\n", imports=["jakarta.servlet.http.HttpServletRequest"]),
        }, "Use.kt")
        self.assertLinks(links, 'wrapped.getParameterValues("b")', "getParameterValues", "Wrapper.kt",
                         "override fun getParameterValues(name: String) = null")
        self.assertNoLink(links, 'request.getParameterValues("a")', "getParameterValues")

    def test_post_on_a_request_chain_is_not_the_test_classs_private_post(self):
        for returns in (": RequestSpecification", ""):
            with self.subTest(returns=returns):
                links = self.resolve({"RestTest.kt": kt(
                    "class RestTest {\n    private fun post(path: String) {}\n"
                    f"    private fun request(){returns} = given()\n"
                    "    fun run(x: Map<String, String>, p: String) {\n"
                    "        request().formParams(x).`when`().post(p)\n"
                    "        request()\n            .formParams(x)\n            .post(p)\n"
                    "        post(\"/own\")\n    }\n}\n",
                    imports=["io.restassured.RestAssured.given", "io.restassured.specification.RequestSpecification"])}, "RestTest.kt")
                self.assertLinks(links, 'post("/own")', "post", "RestTest.kt", "private fun post(path: String) {}")
                self.assertNoLink(links, "request().formParams(x).`when`().post(p)", "post")
                self.assertNoLink(links, ".post(p)", "post")

    def test_type_on_a_lambdas_it_is_not_a_project_interfaces_type(self):
        links = self.resolve({
            "Event.kt": kt("interface Event {\n    fun type(): String\n}\n"),
            "Use.kt": kt("fun run(event: Event, items: List<Element>) {\n    items.map { it.type() }\n    load().forEach { it.type() }\n"
                         "    event.type()\n}\n", imports=["org.library.Element"]),
        }, "Use.kt")
        self.assertLinks(links, "event.type()", "type", "Event.kt", "fun type(): String")
        self.assertNoLink(links, "items.map { it.type() }", "type")
        self.assertNoLink(links, "load().forEach { it.type() }", "type")


class Java(Resolver):
    SERVICE = jv("public class Service {\n    public static Service create() { return new Service(); }\n    public void cancel() {}\n}\n")

    def test_constructors_types_and_calls_on_known_receivers_link(self):
        links = self.resolve({
            "Service.java": self.SERVICE,
            "Use.java": jv("public class Use {\n    private Service field;\n\n    void own() {}\n\n    void run(Service param) {\n"
                           "        Service local = new Service();\n        field.cancel();\n"
                           "        param.cancel();\n        local.cancel();\n        Service.create();\n"
                           "        this.own();\n        own();\n    }\n}\n"),
        }, "Use.java")
        self.assertLinks(links, "private Service field;", "Service", "Service.java", "public class Service {")
        self.assertLinks(links, "Service local = new Service();", "Service", "Service.java", "public class Service {")
        for line in ("field.cancel();", "param.cancel();", "local.cancel();"):
            self.assertLinks(links, line, "cancel", "Service.java", "public void cancel() {}")
        self.assertLinks(links, "Service.create();", "create", "Service.java", "public static Service create() { return new Service(); }")
        self.assertLinks(links, "this.own();", "own", "Use.java", "void own() {}")
        self.assertLinks(links, "own();", "own", "Use.java", "void own() {}")

    def test_a_var_local_of_a_constructed_type_proves_the_receiver(self):
        links = self.resolve({"Service.java": self.SERVICE,
                              "Use.java": jv("public class Use {\n    void run() {\n        var inferred = new Service();\n"
                                             "        inferred.cancel();\n    }\n}\n")}, "Use.java")
        self.assertLinks(links, "inferred.cancel();", "cancel", "Service.java", "public void cancel() {}")

    def test_unknown_receivers_library_types_comments_and_strings_get_nothing(self):
        links = self.resolve({
            "Service.java": self.SERVICE,
            "Use.java": jv("public class Use {\n    void run(Job job, Service known) {\n        job.cancel();\n        load().cancel();\n"
                           "        // known.cancel();\n        String s = \"new Service()\";\n        known.cancel();\n    }\n}\n",
                           imports=["org.library.Job"]),
        }, "Use.java")
        self.assertLinks(links, "known.cancel();", "cancel", "Service.java", "public void cancel() {}")
        for line, name in (("job.cancel();", "cancel"), ("load().cancel();", "cancel"), ("// known.cancel();", "cancel"),
                           ('String s = "new Service()";', "Service")):
            self.assertNoLink(links, line, name)

    def test_the_library_cases_stay_unlinked(self):
        links = self.resolve({
            "Wrapper.java": jv("public class Wrapper {\n    public String[] getParameterValues(String n) { return null; }\n"
                               "    public boolean contains(String n) { return true; }\n    public String type() { return \"\"; }\n}\n"),
            "Use.java": jv("public class Use {\n    private Set<String> ids;\n\n    private void post(String p) {}\n\n"
                           "    void run(HttpServletRequest request, Wrapper wrapped, List<Element> items) {\n"
                           "        request.getParameterValues(\"a\");\n        ids.contains(\"a\");\n"
                           "        given().formParams(x).when().post(\"p\");\n        items.forEach(it -> it.type());\n"
                           "        wrapped.contains(\"b\");\n        post(\"own\");\n    }\n}\n",
                           imports=["java.util.Set", "java.util.List", "org.library.Element", "jakarta.servlet.http.HttpServletRequest"]),
        }, "Use.java")
        self.assertLinks(links, 'wrapped.contains("b");', "contains", "Wrapper.java", "public boolean contains(String n) { return true; }")
        self.assertLinks(links, 'post("own");', "post", "Use.java", "private void post(String p) {}")
        for line, name in (('request.getParameterValues("a");', "getParameterValues"), ('ids.contains("a");', "contains"),
                           ('given().formParams(x).when().post("p");', "post"), ("items.forEach(it -> it.type());", "type")):
            self.assertNoLink(links, line, name)


SHOP = "src/main/java/com/acme/shop/"
SERVICE, CONTROLLER = SHOP + "service/OrderService.java", SHOP + "controller/OrderController.java"
AUDIT, LEDGER, VAULT = SHOP + "service/Audit.java", SHOP + "service/Ledger.java", SHOP + "service/Vault.java"
ORDER = SHOP + "model/Order.java"
REPO_URL = "https://example.invalid/repo/blob/abc1234/"
CHAIN = {
    AUDIT: jv("public class Audit {\n    public void note(String id) {\n        stamp();\n        new Order(id);\n"
              "        new Ledger().post(id);\n    }\n\n" + "".join(f"    int filler{i};\n" for i in range(8)) +
              "    private void stamp() {}\n}\n", "com.acme.shop.service", ["com.acme.shop.model.Order"]),
    LEDGER: jv("public class Ledger {\n    public void post(String id) {\n        new Vault().lock();\n    }\n}\n", "com.acme.shop.service"),
    VAULT: jv("public class Vault {\n    public void lock() {}\n}\n", "com.acme.shop.service"),
}


class Built(unittest.TestCase):
    """The layered fixture where the service calls Audit, which calls Ledger, which calls Vault, none of the three on the map."""
    CALL = "        new Audit().note(id);\n"

    def built(self, call=None):
        tmp = written(self, {}).root
        shutil.copytree(os.path.join(FIXTURES, "layered-java"), tmp, dirs_exist_ok=True)

        def edit(path, old, new):
            with open(os.path.join(tmp, path), encoding="utf-8") as fh:
                text = fh.read()
            self.assertEqual(text.count(old), 1, old)
            with open(os.path.join(tmp, path), "w", encoding="utf-8") as fh:
                fh.write(text.replace(old, new))

        edit(SERVICE, "        return orderRepository", (call or self.CALL) + "        return orderRepository")
        edit(CONTROLLER, "        return orderService.cancelOrder(id);\n    }\n",
             "        log(id);\n        return orderService.cancelOrder(id);\n    }\n\n    private void log(String id) {}\n")
        for path, text in CHAIN.items():
            with open(os.path.join(tmp, path), "w", encoding="utf-8") as fh:
                fh.write(text)
        with open(os.path.join(tmp, "content.json")) as fh:
            content = json.load(fh)
        src = DirSource(tmp, REPO_URL)
        self.src = src
        return build.Page(content, facts.compute(src), src, tmp)

    def line(self, path, text):
        [n] = [i for i, t in enumerate(self.src.lines(path), 1) if t.strip() == text]
        return n


class Embedded(Built):
    def test_the_whole_file_of_a_target_one_click_away_is_embedded_and_one_two_clicks_away_is_not(self):
        d = self.built().payload()
        targets = {t[0] for t in d["nav"]["targets"]}

        self.assertIn(AUDIT, d["files"])
        self.assertEqual(d["files"][AUDIT]["text"], "\n".join(self.src.lines(AUDIT)))
        self.assertIn(LEDGER, targets)
        self.assertNotIn(LEDGER, d["files"])
        self.assertNotIn(VAULT, targets | set(d["files"]))
        self.assertIn(AUDIT, d["nav"]["links"])
        self.assertNotIn(LEDGER, d["nav"]["links"])

    def test_every_link_is_four_numbers_pointing_at_a_target_that_exists(self):
        d = self.built().payload()
        for path, flat in d["nav"]["links"].items():
            self.assertEqual(len(flat) % 4, 0, path)
            self.assertTrue(all(0 <= t < len(d["nav"]["targets"]) for t in flat[3::4]), path)


class Jumps(Built):
    """The page run in jsdom (nav_harness.js): follow, back, and what a jump leaves alone."""

    # Helpers every step can use. `tag` marks an element so a later step can tell that it is the very same node again.
    PRELUDE = r"""
      window.$ = s => document.querySelector(s);
      window.drawer = $('#drawer');
      window.title = () => drawer.querySelector('#d-title').textContent.replace(/\u200b/g, '');
      window.names = sel => [...drawer.querySelectorAll((sel || '') + ' .nv')].map(e => e.textContent);
      window.link = name => [...drawer.querySelectorAll('.ex .nv')].find(e => e.textContent === name);
      window.click = (el, mods) => { const ev = new MouseEvent('click', Object.assign({bubbles: true, cancelable: true}, mods)); el.dispatchEvent(ev); return ev.defaultPrevented; };
      window.jump = name => click(link(name), /Mac/.test(navigator.platform) ? {metaKey: true} : {ctrlKey: true});
      window.press = (code, key, mods) => (document.activeElement || document.body).dispatchEvent(new KeyboardEvent('keydown', Object.assign({code, key: key || code, bubbles: true, cancelable: true}, mods)));
      window.esc = () => press('Escape', 'Escape');
      window.card = id => $(`.node[data-id="${id}"]`).click();
      window.show = () => { const b = drawer.querySelector('.show'); if (b) b.click(); };
      window.seen = () => ({title: title(), scroll: drawer.scrollTop, hash: location.hash, state: (history.state && history.state.nav || []).length,
        back: !!drawer.querySelector('[data-back]'), sameBox: window.box ? window.box.isConnected && drawer.contains(window.box) : null,
        sameFocus: window.had ? document.activeElement === window.had : null, marked: drawer.querySelectorAll('.ln.to').length});
      window.remember = () => { window.box = link('note') ? link('note').closest('.ex') : drawer.querySelector('.ex'); };
    """

    def run_page(self, steps, platform="Linux x86_64", highlight=False, call=None):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        html = "<!doctype html>" + self.built(call).render()
        r = subprocess.run(["node", os.path.join(HERE, "nav_harness.js")], capture_output=True, text=True, timeout=120,
                           input=json.dumps({"html": html, "platform": platform, "highlight": highlight, "steps": [self.PRELUDE] + steps}))
        if r.returncode == 3:
            self.skipTest("jsdom is not installed, run npm ci")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)[1:]

    OPEN = "card('service'); show();"
    # The reader has scrolled, and the box that holds the call is remembered
    FIRST = "drawer.scrollTop = 130; remember(); jump('note'); window.had = window.box.querySelector('.gl[tabindex=\"0\"]'); return seen();"

    def test_each_box_wraps_exactly_the_linked_names_with_and_without_a_highlighter(self):
        for highlight in (False, True):
            with self.subTest(highlight=highlight):
                [_, got] = self.run_page([self.OPEN, "return names('.ex');"], highlight=highlight)
                for name in ("Audit", "note", "findById", "Order"):
                    self.assertIn(name, got)
                self.assertEqual(set(got) - {"Audit", "note", "findById", "Order", "OrderService", "OrderRepository", "cancelOrder"}, set())

    def test_a_name_after_an_emoji_on_its_line_is_wrapped_whole(self):
        [_, got] = self.run_page([self.OPEN, "return names('.ex');"], call='        new Audit().note("\U0001F680" + new Ledger());\n')
        self.assertIn("Ledger", got)

    def test_a_click_without_the_key_is_left_alone(self):
        [_, got] = self.run_page([self.OPEN, "return [click(link('note')), seen(), opened.length];"])
        prevented, after, opened = got
        self.assertFalse(prevented)
        self.assertEqual((after["title"], after["state"], after["back"], opened), ("OrderService", 0, False, 0))

    def test_the_key_is_cmd_on_a_mac_and_ctrl_elsewhere(self):
        for platform, right, wrong in (("MacIntel", "metaKey", "ctrlKey"), ("Linux x86_64", "ctrlKey", "metaKey")):
            with self.subTest(platform=platform):
                [_, ignored, followed] = self.run_page(
                    [self.OPEN, f"click(link('note'), {{{wrong}: true}}); return seen();", f"click(link('note'), {{{right}: true}}); return seen();"],
                    platform=platform)
                self.assertFalse(ignored["back"])
                self.assertEqual((followed["back"], followed["title"]), (True, "Audit.java"))

    def test_one_jump_is_undone_by_escape_the_browser_the_button_and_alt_e_restoring_view_scroll_and_focus(self):
        ways = {"Escape": "esc();", "browser Back": "history.back();", "button": "drawer.querySelector('[data-back]').click();",
                "Alt+E": "press('KeyE', 'e', {altKey: true});"}
        for way, undo in ways.items():
            with self.subTest(way=way):
                [_, inside, _, after] = self.run_page([self.OPEN, self.FIRST, undo, "return seen();"])
                self.assertEqual((inside["title"], inside["back"], inside["sameBox"], inside["state"]), ("Audit.java", True, False, 1))
                self.assertEqual((after["title"], after["back"], after["sameBox"], after["sameFocus"], after["scroll"], after["state"], after["hash"]),
                                 ("OrderService", False, True, True, 130, 0, "#service"))

    def test_three_jumps_are_undone_one_at_a_time_and_a_jump_within_a_box_only_scrolls(self):
        for undo in ("esc();", "history.back();"):
            with self.subTest(undo=undo):
                out = self.run_page([
                    self.OPEN, self.FIRST,
                    "window.view = drawer.querySelector('.ex'); window.before = drawer.scrollTop; jump('stamp'); "
                    "return [seen(), drawer.querySelector('.ex') === view, before];",
                    "drawer.scrollTop = 41; jump('Order'); return seen();",
                    undo, "return [seen(), drawer.querySelector('.ex') === view];",
                    undo, "return [seen(), drawer.querySelector('.ex') === view];",
                    undo, "return seen();"])
                second, third, back2, back1, back0 = out[2], out[3], out[5], out[7], out[9]
                inside, same_view, before = second
                self.assertEqual((inside["title"], inside["state"], same_view), ("Audit.java", 2, True))
                self.assertGreater(inside["scroll"], before)
                self.assertGreater(inside["marked"], 0)
                self.assertEqual((third["title"], third["state"]), ("Order.java", 3))
                self.assertEqual((back2[0]["title"], back2[0]["scroll"], back2[0]["state"], back2[1]), ("Audit.java", 41, 2, True))
                self.assertEqual((back1[0]["scroll"], back1[0]["marked"], back1[0]["state"], back1[1]), (before, 0, 1, True))
                self.assertEqual((back0["title"], back0["sameBox"], back0["sameFocus"], back0["scroll"], back0["state"]),
                                 ("OrderService", True, True, 130, 0))

    def test_a_jump_within_a_cards_own_box_keeps_the_view(self):
        [_, jumped, _, undone] = self.run_page([
            "card('controller'); show();",
            "window.box = drawer.querySelector('.ex'); drawer.scrollTop = 7; jump('log'); return seen();",
            "esc();", "return seen();"])
        self.assertEqual((jumped["title"], jumped["back"], jumped["sameBox"], jumped["state"]), ("OrderController", False, True, 1))
        self.assertGreater(jumped["marked"], 0)
        self.assertEqual((undone["scroll"], undone["marked"], undone["state"], undone["sameBox"]), (7, 0, 0, True))

    def test_the_browsers_forward_goes_into_the_jump_again(self):
        [_, _, _, _, again] = self.run_page([self.OPEN, "jump('note');", "history.back();", "history.forward();", "return seen();"])
        self.assertEqual((again["title"], again["back"], again["state"]), ("Audit.java", True, 1))

    def test_a_target_the_page_does_not_hold_opens_on_github_at_the_head_commit_in_a_new_tab(self):
        [_, _, got] = self.run_page([self.OPEN, "jump('note');", "jump('post'); return [opened, seen()];"])
        [[url, target, features]], after = got
        line = self.line(LEDGER, "public void post(String id) {")
        self.assertEqual((url, target, features), (f"{REPO_URL}{LEDGER}#L{line}-L{line + 2}", "_blank", "noopener"))
        self.assertEqual((after["title"], after["state"]), ("Audit.java", 1))

    def test_leaving_the_card_or_closing_the_panel_drops_the_jumps(self):
        leave = {"another card": "card('controller');", "the same card": "card('service');",
                 "close and reopen": "drawer.querySelector('[data-close]').click(); card('service');"}
        for how, do in leave.items():
            with self.subTest(how=how):
                [_, _, after, _, open_after] = self.run_page([
                    self.OPEN, "jump('note');", do + " return seen();", "esc();", "return drawer.classList.contains('open');"])
                self.assertEqual((after["back"], after["state"]), (False, 0))
                self.assertFalse(open_after, "Escape with no jump left closes the panel")

    # Each asks to go back three times before the first popstate can arrive
    AGAIN = {"Escape": "esc(); esc(); esc();",
             "Back to button": "const b = drawer.querySelector('[data-back]'); click(b); click(b); click(b);",
             "Alt+E": "for (let i = 0; i < 3; i++) press('KeyE', 'e', {altKey: true});",
             "Escape then button": "const b = drawer.querySelector('[data-back]'); esc(); click(b);"}
    WHERE = "return [seen(), drawer.classList.contains('open'), backs];"

    def test_asking_again_before_popstate_goes_back_one_jump_and_the_next_press_works(self):
        for way, again in self.AGAIN.items():
            with self.subTest(way=way):
                out = self.run_page([self.OPEN, "jump('note');", "jump('Order');",
                                     again + " return backs;", self.WHERE, "esc();", self.WHERE])
                asked, (first, first_open, _), (second, second_open, total) = out[3], out[4], out[6]
                self.assertEqual(asked, 1)
                self.assertEqual((first_open, first["title"], first["state"]), (True, "Audit.java", 1))
                self.assertEqual((second_open, second["title"], second["state"], total), (True, "OrderService", 0, 2))

    def test_asking_again_on_the_last_jump_never_leaves_the_card(self):
        for way, again in self.AGAIN.items():
            with self.subTest(way=way):
                [_, _, asked, (after, is_open, _)] = self.run_page([self.OPEN, "jump('note');", again + " return backs;", self.WHERE])
                self.assertEqual((asked, is_open, after["title"], after["hash"]), (1, True, "OrderService", "#service"))

    def test_a_held_escape_does_nothing_to_the_jumps_and_a_fresh_press_then_works(self):
        [_, _, held, (still, still_open, _), _, (after, after_open, total)] = self.run_page([
            self.OPEN, "jump('note');", "press('Escape', 'Escape', {repeat: true}); return backs;", self.WHERE, "esc();", self.WHERE])
        self.assertEqual((held, still_open, still["title"], still["state"]), (0, True, "Audit.java", 1))
        self.assertEqual((after_open, after["title"], after["state"], total), (True, "OrderService", 0, 1))

    def test_a_line_note_can_be_added_in_the_file_view_and_shows_in_the_box_jumped_from(self):
        line = "public Order cancelOrder(String id) {"
        out = self.run_page([
            self.OPEN, "jump('note');",
            # Audit has no link back into the service, so the note goes on the Order it creates, then the reader returns to Audit
            "jump('Order');",
            "const ex = drawer.querySelector('.ex'); ex.querySelector('.gl[data-l=\"3\"]').click(); const ta = ex.querySelector('.nc textarea'); "
            "ta.value = 'why final?'; ta.dispatchEvent(new Event('input', {bubbles: true})); ex.querySelector('.nc .prim').click(); "
            "return {text: ex.textContent, noted: ex.querySelectorAll('.ln.noted').length};",
            "esc();", "esc();", "card('model'); show(); return {text: drawer.querySelector('.ex').textContent, noted: drawer.querySelectorAll('.ex .ln.noted').length};"])
        noted, back = out[3], out[6]
        self.assertIn("why final?", noted["text"])
        self.assertEqual(noted["noted"], 1)
        self.assertIn("why final?", back["text"])
        self.assertEqual(back["noted"], 1)

if __name__ == "__main__":
    unittest.main()
