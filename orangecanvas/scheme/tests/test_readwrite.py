"""
Test read write
"""
import io
import os
import math
from functools import partial

from xml.etree import ElementTree as ET

from ...gui import test
from ...registry import WidgetRegistry, WidgetDescription, CategoryDescription
from ...registry import tests as registry_tests
from ...registry import OutputSignal, InputSignal

from .. import Scheme, SchemeNode, SchemeLink, \
               SchemeArrowAnnotation, SchemeTextAnnotation

from .. import readwrite
from ..readwrite import scheme_to_interm
from ...registry.tests import small_testing_registry


class TestReadWrite(test.QAppTestCase):
    def test_io(self):
        reg = registry_tests.small_testing_registry()

        zero_desc = reg.widget("zero")
        one_desc = reg.widget("one")
        add_desc = reg.widget("add")
        negate = reg.widget("negate")

        scheme = Scheme()
        zero_node = SchemeNode(zero_desc)
        one_node = SchemeNode(one_desc)
        add_node = SchemeNode(add_desc)
        negate_node = SchemeNode(negate)

        scheme.add_node(zero_node)
        scheme.add_node(one_node)
        scheme.add_node(add_node)
        scheme.add_node(negate_node)

        scheme.add_link(SchemeLink(zero_node, "value", add_node, "left"))
        scheme.add_link(SchemeLink(one_node, "value", add_node, "right"))
        scheme.add_link(SchemeLink(add_node, "result", negate_node, "value"))

        scheme.add_annotation(SchemeArrowAnnotation((0, 0), (10, 10)))
        scheme.add_annotation(SchemeTextAnnotation((0, 100, 200, 200), "$$"))

        stream = io.BytesIO()
        readwrite.scheme_to_ows_stream(scheme, stream, pretty=True)

        stream.seek(0)

        scheme_1 = readwrite.scheme_load(Scheme(), stream, reg)

        self.assertTrue(len(scheme.nodes) == len(scheme_1.nodes))
        self.assertTrue(len(scheme.links) == len(scheme_1.links))
        self.assertTrue(len(scheme.annotations) == len(scheme_1.annotations))

        for n1, n2 in zip(scheme.nodes, scheme_1.nodes):
            self.assertEqual(n1.position, n2.position)
            self.assertEqual(n1.title, n2.title)

        for link1, link2 in zip(scheme.links, scheme_1.links):
            self.assertEqual(link1.source_type(), link2.source_type())
            self.assertEqual(link1.sink_type(), link2.sink_type())

            self.assertEqual(link1.source_channel.name,
                             link2.source_channel.name)

            self.assertEqual(link1.sink_channel.name,
                             link2.sink_channel.name)

            self.assertEqual(link1.enabled, link2.enabled)

        for annot1, annot2 in zip(scheme.annotations, scheme_1.annotations):
            self.assertIs(type(annot1), type(annot2))
            if isinstance(annot1, SchemeTextAnnotation):
                self.assertEqual(annot1.text, annot2.text)
                self.assertEqual(annot1.rect, annot2.rect)
            else:
                self.assertEqual(annot1.start_pos, annot2.start_pos)
                self.assertEqual(annot1.end_pos, annot2.end_pos)

    def test_safe_evals(self):
        s = readwrite.string_eval(r"'\x00\xff'")
        self.assertEqual(s, chr(0) + chr(255))

        with self.assertRaises(ValueError):
            readwrite.string_eval("3")

        with self.assertRaises(ValueError):
            readwrite.string_eval("[1, 2]")

        t = readwrite.tuple_eval("(1, 2.0, 'a')")
        self.assertEqual(t, (1, 2.0, 'a'))

        with self.assertRaises(ValueError):
            readwrite.tuple_eval("u'string'")

        with self.assertRaises(ValueError):
            readwrite.tuple_eval("(1, [1, [2, ]])")

        self.assertIs(readwrite.terminal_eval("True"), True)
        self.assertIs(readwrite.terminal_eval("False"), False)
        self.assertIs(readwrite.terminal_eval("None"), None)
        self.assertEqual(readwrite.terminal_eval("42"), 42)
        self.assertEqual(readwrite.terminal_eval("42."), 42.)
        self.assertEqual(readwrite.terminal_eval("'42'"), '42')
        self.assertEqual(readwrite.terminal_eval(r"b'\xff\x00'"), b'\xff\x00')
        with self.assertRaises(ValueError):
            readwrite.terminal_eval("...")
        with self.assertRaises(ValueError):
            readwrite.terminal_eval("{}")

    def test_literal_dump(self):
        struct = {1: [{(1, 2): ""}],
                  True: 1.0,
                  None: None}

        s = readwrite.literal_dumps(struct)
        self.assertEqual(readwrite.literal_loads(s), struct)

        with self.assertRaises(ValueError):
            recur = [1]
            recur.append(recur)
            readwrite.literal_dumps(recur)

        with self.assertRaises(TypeError):
            readwrite.literal_dumps(self)

        with self.assertRaises(TypeError):
            readwrite.literal_dumps(float("nan"))

    def test_resolve_replaced(self):
        tree = ET.parse(io.BytesIO(FOOBAR_v20.encode()))
        parsed = readwrite.parse_ows_etree_v_2_0(tree)

        self.assertIsInstance(parsed, readwrite._scheme)
        self.assertEqual(parsed.version, "2.0")
        self.assertTrue(len(parsed.nodes) == 2)
        self.assertTrue(len(parsed.links) == 2)

        qnames = [node.qualified_name for node in parsed.nodes]
        self.assertSetEqual(set(qnames), set(["package.foo", "package.bar"]))

        reg = foo_registry()

        parsed = readwrite.resolve_replaced(parsed, reg)

        qnames = [node.qualified_name for node in parsed.nodes]
        self.assertSetEqual(set(qnames),
                            set(["package.foo", "frob.bar"]))
        projects = [node.project_name for node in parsed.nodes]
        self.assertSetEqual(set(projects), set(["Foo", "Bar"]))

    def test_scheme_to_interm(self):
        workflow = Scheme()
        workflow.load_from(
            io.BytesIO(FOOBAR_v20.encode()),
            registry=foo_registry(with_replaces=False),
        )

        tree = ET.parse(io.BytesIO(FOOBAR_v20.encode()))
        parsed = readwrite.parse_ows_etree_v_2_0(tree)

        interm = scheme_to_interm(workflow)
        self.assertEqual(parsed, interm)

    def test_properties_serialize(self):
        workflow = Scheme()
        workflow.load_from(
            io.BytesIO(FOOBAR_v20.encode()),
            registry=foo_registry(with_replaces=True),
        )
        n1, n2 = workflow.nodes
        self.assertEqual(n1.properties, {"a": 1, "b": 2})
        self.assertEqual(n2.properties, {"a": 1, "b": 2})
        f = io.BytesIO()
        workflow.save_to(
            f, data_serializer=partial(readwrite.default_serializer,
                                       data_format="json"))
        f.seek(0)
        scheme = readwrite.parse_ows_stream(f)
        self.assertEqual(scheme.nodes[0].data.format, "json")
        f.seek(0)
        rl = []
        rl.append(rl)
        n2.properties = {"a": {"b": rl}}
        with self.assertRaises(readwrite.UnserializableValueError):
            workflow.save_to(f)

        n2.properties = {"a": {"b": Obj()}}

        with self.assertRaises(readwrite.UnserializableTypeError):
            workflow.save_to(f)

    def test_properties_serialize_pickle_fallback(self):
        reg = small_testing_registry()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"))
        workflow.add_node(node)
        rl = []
        rl.append(rl)
        node.properties = {"a": {"b": Obj()}}
        f = io.BytesIO()
        workflow.save_to(f, pickle_fallback=True)
        contents = f.getvalue()
        w1 = Scheme()

        with self.assertRaises(readwrite.UnsupportedPickleFormatError):
            w1.load_from(io.BytesIO(contents), registry=reg)

        w1.clear()
        w1.load_from(
            io.BytesIO(contents), registry=reg,
            data_deserializer=readwrite.unsafe_deserializer
        )
        self.assertEqual(node.properties, w1.nodes[0].properties)

    def test_properties_serialize_pickle_fallback_non_finite_float(self):
        # Non-finite floats can not be represented as python literals;
        # serialization must fall back to pickle instead of raising.
        reg = small_testing_registry()
        node = SchemeNode(reg.widget("one"))
        node.properties = {"a": float("inf"), "b": float("-inf"),
                           "c": float("nan")}

        data, format_ = readwrite.default_serializer_with_pickle_fallback(node)
        self.assertEqual(format_, "pickle")

        restored = readwrite.default_deserializer_with_pickle_fallback(data, format_)
        self.assertEqual(restored["a"], float("inf"))
        self.assertEqual(restored["b"], float("-inf"))
        self.assertTrue(math.isnan(restored["c"]))

        # literal_dumps itself must raise UnserializableTypeError
        # (a TypeError subclass) for non-finite floats.
        with self.assertRaises(readwrite.UnserializableTypeError):
            readwrite.literal_dumps({"x": float("inf")})
        with self.assertRaises(readwrite.UnserializableTypeError):
            readwrite.literal_dumps(float("nan"), relaxed_types=False)

    def test_properties_deserialize_error_handler(self):
        reg = small_testing_registry()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"))
        workflow.add_node(node)
        node.properties = {"a": {"b": Obj()}}
        f = io.BytesIO()
        workflow.save_to(f, data_serializer=readwrite.unsafe_serializer)
        contents = f.getvalue()
        workflow = Scheme()

        errors = []
        warnings = []
        workflow.load_from(
            io.BytesIO(contents), registry=reg, error_handler=errors.append,
            warning_handler=warnings.append,
        )
        self.assertEqual(len(errors), 1)
        self.assertEqual(len(warnings), 1)

        self.assertIsInstance(errors[0], readwrite.UnsupportedPickleFormatError)
        self.assertIs(errors[0].node, workflow.nodes[0])
        self.assertIsInstance(warnings[0], readwrite.PickleDataWarning)
        self.assertIs(warnings[0].node, workflow.nodes[0])

    def test_pickle_fallback_respects_widget_allowed_types(self):
        # A custom type declared in the widget's allowed_property_types
        # round-trips through the safe (restricted) path, without any
        # unsafe deserializer.
        reg = _registry_with_allowed_types()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"))
        workflow.add_node(node)
        node.properties = {"p": _PicklableProp(42)}
        f = io.BytesIO()
        workflow.save_to(
            f, data_serializer=readwrite.default_serializer_with_pickle_fallback)
        w2 = Scheme()
        w2.load_from(
            io.BytesIO(f.getvalue()), registry=reg,
            data_deserializer=readwrite.default_deserializer_with_pickle_fallback)
        self.assertEqual(w2.nodes[0].properties, {"p": _PicklableProp(42)})

        # The same payload is refused for a widget that does not declare
        # the type in its allowed_property_types.
        reg2 = small_testing_registry()
        w3 = Scheme()
        errors, warnings = [], []
        w3.load_from(
            io.BytesIO(f.getvalue()), registry=reg2,
            error_handler=errors.append, warning_handler=warnings.append,
            data_deserializer=readwrite.default_deserializer_with_pickle_fallback)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], readwrite.UnsafeUnpicklingError)
        self.assertIn("_PicklableProp", errors[0].name)
        self.assertIs(errors[0].node, w3.nodes[0])
        self.assertEqual(len(warnings), 1)
        self.assertIsInstance(warnings[0], readwrite.PickleDataWarning)
        self.assertIn("_PicklableProp", str(warnings[0]))

    def test_hostile_pickle_refused_with_pickle_data_warning(self):
        # A pickle payload containing a disallowed type (os.system) must
        # be refused with UnsafeUnpicklingError and PickleDataWarning;
        # the node is loaded without properties and marked with the
        # deserialization error.
        reg = small_testing_registry()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"))
        workflow.add_node(node)
        node.properties = {"evil": os.system}
        f = io.BytesIO()
        workflow.save_to(f, data_serializer=readwrite.unsafe_serializer)
        contents = f.getvalue()

        w2 = Scheme()
        errors, warnings = [], []
        w2.load_from(
            io.BytesIO(contents), registry=reg,
            error_handler=errors.append, warning_handler=warnings.append,
            data_deserializer=readwrite.default_deserializer_with_pickle_fallback)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], readwrite.UnsafeUnpicklingError)
        self.assertIn("system", errors[0].name)
        self.assertIs(errors[0].node, w2.nodes[0])
        self.assertEqual(len(warnings), 1)
        self.assertIsInstance(warnings[0], readwrite.PickleDataWarning)
        self.assertIn("system", str(warnings[0]))
        # the offending properties were not restored
        self.assertNotIn("evil", w2.nodes[0].properties)
        # the node is marked with a QObject dynamic property describing
        # the error
        self.assertIsNotNone(
            w2.nodes[0].property("__ows_data_deserialization_error"))


class Obj:
    def __eq__(self, other):
        return isinstance(other, Obj)


class _PicklableProp:
    """Module-level property class for allowed_property_types tests."""

    def __init__(self, value):
        self.value = value

    def __reduce__(self):
        return (_PicklableProp, (self.value,))

    def __eq__(self, other):
        return (isinstance(other, _PicklableProp)
                and self.value == other.value)


def _registry_with_allowed_types():
    """Registry with a widget allowing _PicklableProp in pickle format."""
    reg = WidgetRegistry()
    reg.register_category(CategoryDescription("Constants"))
    reg.register_widget(
        WidgetDescription(
            name="one",
            id="one",
            qualified_name="one",
            outputs=[OutputSignal("value", "int")],
            allowed_property_types=[f"{__name__}:_PicklableProp"],
        )
    )
    return reg


def foo_registry(with_replaces=True):
    reg = WidgetRegistry()
    reg.register_category(CategoryDescription("Quack"))
    reg.register_widget(
        WidgetDescription(
            name="Foo",
            id="foooo",
            qualified_name="package.foo",
            project_name="Foo",
            category="Quack",
            outputs=[
                OutputSignal("foo", "str"),
                OutputSignal("foo1", "int"),
            ]
        )
    )
    reg.register_widget(
        WidgetDescription(
            name="Bar",
            id="barrr",
            qualified_name="frob.bar" if with_replaces else "package.bar",
            project_name="Bar",
            replaces=["package.bar"] if with_replaces else [],
            category="Quack",
            inputs=[
                InputSignal("bar", "str", "bar"),
                InputSignal("bar1", "int", "bar1"),
            ]
        )
    )
    return reg


FOOBAR_v20 = """<?xml version="1.0" ?>
<scheme title="FooBar" description="Foo to the bar" version="2.0">
    <nodes>
        <node id="0" title="Foo" position="1, 2" project_name="Foo"
              qualified_name="package.foo" name="Foo" />
        <node id="1" title="Bar" position="2, 3" project_name="Bar"
              qualified_name="package.bar" name="Bar" />
    </nodes>
    <links>
        <link enabled="true" id="0" sink_channel="bar" sink_node_id="1"
              source_channel="foo" source_node_id="0" />
        <link enabled="false" id="1" sink_channel="bar1" sink_node_id="1"
              source_channel="foo1" source_node_id="0" />
    </links>
    <annotations>
        <text id="0" rect="10, 10, 30, 30" type="text/plain">Hello World</text>
        <arrow id="1" start="30, 30" end="60, 60" fill="red" />
    </annotations>
    <node_properties>
        <properties format="literal" node_id="0">{'a': 1, 'b': 2}</properties>
        <properties format="literal" node_id="1">{'a': 1, 'b': 2}</properties>
    </node_properties>
</scheme>
"""
