"""
Test read write
"""
import io
import os
import math
import pickle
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
            self.assertEqual(link1.source_types(), link2.source_types())
            self.assertEqual(link1.sink_types(), link2.sink_types())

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
        workflow.save_to(f, pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        w2 = Scheme()
        w2.load_from(
            io.BytesIO(f.getvalue()), registry=reg,
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        self.assertEqual(w2.nodes[0].properties, {"p": _PicklableProp(42)})

        # The same payload is refused for a widget that does not declare
        # the type in its allowed_property_types.
        reg2 = small_testing_registry()
        w3 = Scheme()
        errors, warnings = [], []
        w3.load_from(
            io.BytesIO(f.getvalue()), registry=reg2,
            error_handler=errors.append, warning_handler=warnings.append,
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], readwrite.UnsafeUnpicklingError)
        self.assertIn("_PicklableProp", errors[0].name)
        self.assertIs(errors[0].node, w3.nodes[0])
        self.assertEqual(len(warnings), 1)
        self.assertIsInstance(warnings[0], readwrite.PickleDataWarning)
        self.assertIn("_PicklableProp", str(warnings[0]))

    def test_pickle_fallback_policy_normalization(self):
        # The legacy boolean form maps True to UNRESTRICTED and
        # False/None to NONE; enum members pass through and invalid
        # values are rejected.
        self.assertIs(
            readwrite._normalize_pickle_fallback(True),
            readwrite.PickleFallback.UNRESTRICTED)
        self.assertIs(
            readwrite._normalize_pickle_fallback(False),
            readwrite.PickleFallback.NONE)
        self.assertIs(
            readwrite._normalize_pickle_fallback(None),
            readwrite.PickleFallback.NONE)
        self.assertIs(
            readwrite._normalize_pickle_fallback(
                readwrite.PickleFallback.RESTRICTED),
            readwrite.PickleFallback.RESTRICTED)
        with self.assertRaises(TypeError):
            readwrite._normalize_pickle_fallback("restricted")

    def test_pickle_fallback_mutually_exclusive(self):
        # A non-NONE pickle_fallback cannot be combined with an explicit
        # data_serializer / data_deserializer.
        reg = small_testing_registry()
        workflow = Scheme()
        workflow.add_node(SchemeNode(reg.widget("one")))
        with self.assertRaises(TypeError):
            readwrite.scheme_to_ows_stream(
                workflow, io.BytesIO(), pickle_fallback=True,
                data_serializer=readwrite.unsafe_serializer)
        with self.assertRaises(TypeError):
            readwrite.scheme_load(
                Scheme(), io.BytesIO(UNKNOWN_NODE_OWS.encode("utf-8")),
                registry=reg,
                data_deserializer=readwrite.unsafe_deserializer,
                pickle_fallback=readwrite.PickleFallback.RESTRICTED)

    def test_allowed_with_custom_unpickler_class_raises(self):
        # 'allowed' is only meaningful with the default restricted
        # unpickler.
        with self.assertRaises(ValueError):
            readwrite.default_deserializer_with_pickle_fallback(
                "", "pickle", unpickler_class=pickle.Unpickler,
                allowed=["x:y"])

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
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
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

    def test_strip_unsafe_data_drops_disallowed_pickle(self):
        # Pickle payloads with disallowed types are dropped (the node
        # is kept with empty properties), links to kept nodes survive
        # and an UnsafeDataWarning is emitted for the lost node.
        reg = small_testing_registry()
        workflow = Scheme()
        one = SchemeNode(reg.widget("one"), title="NodeAlpha")
        add = SchemeNode(reg.widget("add"), title="NodeBeta")
        workflow.add_node(one)
        workflow.add_node(add)
        workflow.add_link(SchemeLink(one, "value", add, "left"))
        one.properties = {"evil": os.system}
        add.properties = {"b": 2}

        desc = scheme_to_interm(
            workflow, data_serializer=readwrite.unsafe_serializer)
        self.assertEqual(desc.nodes[0].data.format, "pickle")

        warnings = []
        stripped = readwrite.strip_unsafe_data(
            desc, _descriptions(workflow),
            warning_handler=warnings.append)

        # the node is kept, but its data is dropped
        self.assertEqual(len(stripped.nodes), 2)
        self.assertIsNone(stripped.nodes[0].data)
        self.assertEqual(stripped.nodes[1].data.format, "literal")
        # links between kept nodes are not affected
        self.assertEqual(len(stripped.links), 1)

        self.assertEqual(len(warnings), 1)
        self.assertIsInstance(warnings[0], readwrite.UnsafeDataWarning)
        self.assertEqual(warnings[0].node_title, "NodeAlpha")

        # the stripped scheme serializes without pickle data and loads
        # back with the restricted deserializer
        f = io.BytesIO()
        readwrite.interm_to_etree_2_0(stripped).write(f, encoding="utf-8")
        self.assertNotIn(b"pickle", f.getvalue())
        w2 = Scheme()
        w2.load_from(
            io.BytesIO(f.getvalue()), registry=reg,
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        self.assertEqual(len(w2.nodes), 2)
        self.assertEqual(w2.nodes[0].properties, {})
        self.assertEqual(len(w2.links), 1)

    def test_strip_unsafe_data_keeps_allowed_pickle(self):
        # Pickle payloads whose types are in the widget's
        # allowed_property_types are kept unchanged.
        reg = _registry_with_allowed_types()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"), title="NodeAlpha")
        workflow.add_node(node)
        node.properties = {"p": _PicklableProp(42)}

        desc = scheme_to_interm(
            workflow, data_serializer=readwrite.unsafe_serializer)
        warnings = []
        stripped = readwrite.strip_unsafe_data(
            desc, _descriptions(workflow),
            warning_handler=warnings.append)

        self.assertEqual(warnings, [])
        self.assertIsNotNone(stripped.nodes[0].data)
        self.assertEqual(stripped.nodes[0].data.format, "pickle")

        # the payload loads back with the restricted deserializer
        f = io.BytesIO()
        readwrite.interm_to_etree_2_0(stripped).write(f, encoding="utf-8")
        w2 = Scheme()
        w2.load_from(
            io.BytesIO(f.getvalue()), registry=reg,
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        self.assertEqual(w2.nodes[0].properties, {"p": _PicklableProp(42)})

    def test_strip_unsafe_data_keeps_literal(self):
        # Node properties in literal format are safe to load and are
        # left untouched.
        reg = small_testing_registry()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"), title="NodeAlpha")
        workflow.add_node(node)
        node.properties = {"a": 1}

        desc = scheme_to_interm(workflow)
        warnings = []
        stripped = readwrite.strip_unsafe_data(
            desc, _descriptions(workflow),
            warning_handler=warnings.append)

        self.assertEqual(warnings, [])
        self.assertEqual(stripped.nodes[0].data.format, "literal")
        self.assertEqual(stripped.nodes[0].data.data, "{'a': 1}")

    def test_safe_scheme_to_ows_stream_degrades_unserializable_nodes(self):
        # Nodes whose properties cannot be serialized at all (a local
        # lambda fails both the literal format and pickle) are kept
        # with empty properties and reported, instead of failing the
        # whole save with an exception.
        reg = small_testing_registry()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"), title="NodeAlpha")
        workflow.add_node(node)
        node.properties = {"f": lambda: 1}

        f = io.BytesIO()
        warnings = []
        readwrite.safe_scheme_to_ows_stream(
            workflow, f, warning_handler=warnings.append)

        self.assertEqual(len(warnings), 1)
        self.assertIsInstance(warnings[0], readwrite.UnsafeDataWarning)
        self.assertEqual(warnings[0].node_title, "NodeAlpha")

        # the node is preserved and loads back without properties
        w2 = Scheme()
        w2.load_from(io.BytesIO(f.getvalue()), registry=reg)
        self.assertEqual(len(w2.nodes), 1)
        self.assertEqual(w2.nodes[0].properties, {})

    def test_safe_scheme_to_ows_stream_drops_unsafe_data(self):
        # End-to-end: safe serialization keeps all nodes, drops both
        # disallowed pickle payloads and unserializable properties,
        # keeps the safe data and warns about every loss.
        reg = small_testing_registry()
        workflow = Scheme()
        unsafe = SchemeNode(reg.widget("one"), title="NodeUnsafe")
        unserializable = SchemeNode(reg.widget("add"), title="NodeBroken")
        safe = SchemeNode(reg.widget("sub"), title="NodeSafe")
        workflow.add_node(unsafe)
        workflow.add_node(unserializable)
        workflow.add_node(safe)
        workflow.add_link(SchemeLink(unsafe, "value", safe, "left"))
        unsafe.properties = {"evil": os.system}
        unserializable.properties = {"f": lambda: 1}
        safe.properties = {"a": 1}

        f = io.BytesIO()
        warnings = []
        readwrite.safe_scheme_to_ows_stream(
            workflow, f, warning_handler=warnings.append)
        contents = f.getvalue()

        self.assertNotIn(b"pickle", contents)
        self.assertEqual(sorted(w.node_title for w in warnings),
                         ["NodeBroken", "NodeUnsafe"])
        self.assertTrue(all(
            isinstance(w, readwrite.UnsafeDataWarning) for w in warnings))

        w2 = Scheme()
        errors = []
        w2.load_from(
            io.BytesIO(contents), registry=reg, error_handler=errors.append,
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        self.assertEqual(errors, [])
        self.assertEqual(len(w2.nodes), 3)
        by_title = {n.title: n for n in w2.nodes}
        self.assertEqual(by_title["NodeUnsafe"].properties, {})
        self.assertEqual(by_title["NodeBroken"].properties, {})
        self.assertEqual(by_title["NodeSafe"].properties, {"a": 1})
        self.assertEqual(len(w2.links), 1)

    def test_safe_copy_keeps_custom_metaclass_types(self):
        """Safe copy keeps properties of classes with a custom metaclass
        whose name is in allowed_property_types.

        The safe-copy strip pass validates payloads with the restricted
        unpickler, which only consults the class name (not the
        metaclass), so such types survive a safe copy.
        """
        reg = _registry_with_allowed_types()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"), title="NodeAlpha")
        workflow.add_node(node)
        node.properties = {"a": _MetaProp(42)}

        f = io.BytesIO()
        warnings = []
        readwrite.safe_scheme_to_ows_stream(
            workflow, f, warning_handler=warnings.append)

        # The property was kept, so no data loss warning.
        self.assertEqual(warnings, [])

        # The payload survives as pickle and loads back with the
        # restricted deserializer (the class name is in
        # allowed_property_types).
        self.assertIn(b"pickle", f.getvalue())
        w2 = Scheme()
        errors = []
        w2.load_from(
            io.BytesIO(f.getvalue()), registry=reg,
            error_handler=errors.append,
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        self.assertEqual(errors, [])
        self.assertEqual(w2.nodes[0].properties, {"a": _MetaProp(42)})

    def test_ows_stream_restricted_matches_safe_scheme(self):
        # scheme_to_ows_stream with pickle_fallback=RESTRICTED has the
        # same semantics as safe_scheme_to_ows_stream: unsafe payloads
        # are dropped (with a warning via warnings.warn) and safe data
        # is kept.
        reg = _registry_with_allowed_types()
        workflow = Scheme()
        unsafe = SchemeNode(reg.widget("one"), title="NodeUnsafe")
        safe = SchemeNode(reg.widget("one"), title="NodeSafe")
        workflow.add_node(unsafe)
        workflow.add_node(safe)
        unsafe.properties = {"evil": os.system}
        safe.properties = {"a": 1}

        f_restricted = io.BytesIO()
        with self.assertWarns(readwrite.UnsafeDataWarning):
            readwrite.scheme_to_ows_stream(
                workflow, f_restricted,
                pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        contents = f_restricted.getvalue()

        # Same result as the dedicated safe-copy function.
        f_safe = io.BytesIO()
        warnings = []
        readwrite.safe_scheme_to_ows_stream(
            workflow, f_safe, warning_handler=warnings.append)
        self.assertEqual(contents, f_safe.getvalue())

        self.assertNotIn(b"pickle", contents)
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].node_title, "NodeUnsafe")

        w2 = Scheme()
        errors = []
        w2.load_from(
            io.BytesIO(contents), registry=reg, error_handler=errors.append,
            pickle_fallback=readwrite.PickleFallback.RESTRICTED)
        self.assertEqual(errors, [])
        by_title = {n.title: n for n in w2.nodes}
        self.assertEqual(by_title["NodeUnsafe"].properties, {})
        self.assertEqual(by_title["NodeSafe"].properties, {"a": 1})

    def test_strip_unsafe_data_unknown_widget_is_dropped(self):
        # A node whose qualified name has no description falls back to
        # the empty allow list: its pickle payload is dropped.
        reg = small_testing_registry()
        workflow = Scheme()
        node = SchemeNode(reg.widget("one"), title="NodeAlpha")
        workflow.add_node(node)
        node.properties = {"p": _PicklableProp(42)}

        desc = scheme_to_interm(
            workflow, data_serializer=readwrite.unsafe_serializer)
        warnings = []
        stripped = readwrite.strip_unsafe_data(
            desc, {}, warning_handler=warnings.append)

        self.assertIsNone(stripped.nodes[0].data)
        self.assertEqual(len(warnings), 1)
        self.assertIsInstance(warnings[0], readwrite.UnsafeDataWarning)
        self.assertEqual(warnings[0].node_title, "NodeAlpha")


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


class _MetaPropMeta(type):
    """Metaclass for testing types with a custom metaclass."""


class _MetaProp(metaclass=_MetaPropMeta):
    """Property class with a custom metaclass, allowed by class name.

    RestrictedUnpickler only consults the class itself, not its
    metaclass (``type`` of the class). The safe-copy strip pass
    (readwrite.strip_unsafe_data) validates payloads with the
    unpickler, so such types survive a safe copy.
    """

    def __init__(self, value):
        self.value = value

    def __reduce__(self):
        return (_MetaProp, (self.value,))

    def __eq__(self, other):
        return isinstance(other, _MetaProp) and self.value == other.value


def _registry_with_allowed_types():
    """Registry with a widget allowing _PicklableProp and _MetaProp
    in pickle format."""
    reg = WidgetRegistry()
    reg.register_category(CategoryDescription("Constants"))
    reg.register_widget(
        WidgetDescription(
            name="one",
            id="one",
            qualified_name="one",
            outputs=[OutputSignal("value", "int")],
            allowed_property_types=[
                f"{__name__}:_PicklableProp",
                f"{__name__}:_MetaProp",
            ],
        )
    )
    return reg


def _descriptions(scheme):
    """Map qualified names of a scheme's node descriptions to the
    descriptions themselves (for readwrite.strip_unsafe_data)."""
    return {
        node.description.qualified_name: node.description
        for node in scheme.nodes
    }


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


UNKNOWN_NODE_OWS = """<?xml version="1.0" ?>
<scheme title="t" version="2.0">
    <nodes>
        <node id="0" title="One" position="0, 0" project_name=""
              qualified_name="one" name="one" version="" />
        <node id="1" title="Add" position="0, 0" project_name=""
              qualified_name="add" name="add" version="" />
        <node id="2" title="Ghost" position="0, 0" project_name=""
              qualified_name="ghost.widget" name="ghost" version="" />
    </nodes>
    <links>
        <link enabled="true" id="0" sink_channel="left" sink_node_id="1"
              source_channel="value" source_node_id="0" />
        <link enabled="true" id="1" sink_channel="value" sink_node_id="2"
              source_channel="value" source_node_id="0" />
    </links>
    <session_state>
        <window_groups>
            <group name="g" default="true">
                <window_state node_id="0">AA==</window_state>
                <window_state node_id="2">AA==</window_state>
            </group>
        </window_groups>
    </session_state>
</scheme>
"""

REPLACED_NODE_OWS = """<?xml version="1.0" ?>
<scheme title="t" version="2.0">
    <nodes>
        <node id="0" title="Bar" position="0, 0" project_name="Bar"
              qualified_name="package.bar" name="Bar" version="" />
    </nodes>
</scheme>
"""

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
