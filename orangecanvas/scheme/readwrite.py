"""
Scheme save/load routines.

"""
import ast
import base64
import binascii
import io
import json
import logging
import math
import numbers
import pickle
import pprint
import typing
import warnings
from ast import literal_eval
from functools import partial
from itertools import chain
from enum import Enum
from typing import (
    Any, AnyStr, Callable, cast, Collection, Dict, IO, List, Literal,
    Mapping, NamedTuple, Optional, Tuple, TypeGuard, Union,
)
from xml.etree.ElementTree import Element, ElementTree, TreeBuilder, parse

from . import SchemeNode, SchemeLink
from .annotations import SchemeTextAnnotation, SchemeArrowAnnotation
from .errors import IncompatibleChannelTypeError

from ..registry import global_registry, WidgetRegistry
from ..registry import WidgetDescription, InputSignal, OutputSignal
from ..utils import findf
from ..utils.pickle import RestrictedUnpickler, UnsafeUnpicklingError

log = logging.getLogger(__name__)

# protocol v4 is supported since Python 3.4, protocol v5 since Python 3.8
PICKLE_PROTOCOL = 4


class PickleFallback(Enum):
    """
    Pickle policy for node property (de)serialization.

    Members
    -------
    NONE
        No pickle; only the ``literal`` and ``json`` formats are used.
        Pickle payloads in loaded files are rejected.
    RESTRICTED
        Pickle is used as a fallback, restricted to the types listed in
        the widget's ``allowed_property_types`` (in addition to
        :attr:`RestrictedUnpickler.BUILTINS` and ``EXTRA``). When
        deserializing, payloads with disallowed types are rejected;
        when serializing, the output is limited to data that the
        restricted deserializer can restore (unsafe payloads are
        dropped, as in :func:`safe_scheme_to_ows_stream`).
    UNRESTRICTED
        Pickle is used as a fallback without restrictions. Only use
        with trusted data sources: unpickling can execute arbitrary
        code.

    See Also
    --------
    _normalize_pickle_fallback
    """

    NONE = "none"
    RESTRICTED = "restricted"
    UNRESTRICTED = "unrestricted"


# Accepted values for the ``pickle_fallback`` argument: an enum member,
# or the legacy boolean form (``True`` is equivalent to
# :attr:`PickleFallback.UNRESTRICTED`, ``False``/``None`` to
# :attr:`PickleFallback.NONE`).
PickleFallbackPolicy = Union[bool, PickleFallback, None]


def _normalize_pickle_fallback(value: PickleFallbackPolicy) -> PickleFallback:
    """Normalize a ``pickle_fallback`` argument to a :class:`PickleFallback`
    member.

    The legacy boolean form maps ``True`` to
    :attr:`PickleFallback.UNRESTRICTED` (the historical behaviour of
    ``pickle_fallback=True``, which serialized without restrictions) and
    ``False``/``None`` to :attr:`PickleFallback.NONE`.
    """
    if isinstance(value, PickleFallback):
        return value
    if isinstance(value, bool):
        return PickleFallback.UNRESTRICTED if value else PickleFallback.NONE
    if value is None:
        return PickleFallback.NONE
    raise TypeError(
        f"Invalid pickle_fallback value: {value!r}; expected a "
        f"PickleFallback member, bool or None")


class UnknownWidgetDefinition(Exception):
    pass


class DeserializationWarning(UserWarning):
    node = None  # type: Optional[SchemeNode]


class PickleDataWarning(DeserializationWarning):
    pass


def _ast_parse_expr(source):
    # type: (str) -> ast.Expression
    node = ast.parse(source, "<source>", mode="eval")
    assert isinstance(node, ast.Expression)
    return node


def string_eval(source):
    # type: (str) -> str
    """
    Evaluate a python string literal `source`. Raise ValueError if
    `source` is not a string literal.

    >>> string_eval("'a string'")
    a string

    """
    node = _ast_parse_expr(source)
    body = node.body
    if not _is_constant(body, (str,)):
        raise ValueError("%r is not a string literal" % source)
    return body.value


def tuple_eval(source):
    # type: (str) -> tuple
    """
    Evaluate a python tuple literal `source` where the elements are
    constrained to be int, float or string. Raise ValueError if not
    a tuple literal.

    >>> tuple_eval("(1, 2, '3')")
    (1, 2, '3')

    """
    node = _ast_parse_expr(source)
    if not isinstance(node.body, ast.Tuple):
        raise ValueError("%r is not a tuple literal" % source)

    if not all(_is_constant(el, (str, float, complex, int)) or
               # allow signed number literals in Python3 (i.e. -1|+1|-1.0)
               (isinstance(el, ast.UnaryOp) and
                isinstance(el.op, (ast.UAdd, ast.USub)) and
                _is_constant(el.operand, (float, complex, int)))
               for el in node.body.elts):
        raise ValueError("Can only contain numbers or strings")

    return literal_eval(source)


def terminal_eval(source):
    # type: (str) -> Union[str, bytes, int, float, complex,  bool, None]
    """
    Evaluate a python 'constant' (string, number, None, True, False)
    `source`. Raise ValueError is not a terminal literal.

    >>> terminal_eval("True")
    True

    """
    node = _ast_parse_expr(source)
    return _terminal_value(node.body)


def _terminal_value(node):
    # type: (ast.AST) -> Union[str, bytes, int, float, complex, None]
    if _is_constant(node, (str, bytes, int, float, complex, type(None))):
        return node.value
    raise ValueError("Not a terminal")


def _is_constant(
        node: ast.AST, types: Tuple[type, ...]
) -> TypeGuard[ast.Constant]:
    return isinstance(node, ast.Constant) and isinstance(node.value, types)


# Intermediate scheme representation
_scheme = NamedTuple(
    "_scheme", [
        ("title", str),
        ("version", str),
        ("description", str),
        ("nodes", List['_node']),
        ("links", List['_link']),
        ("annotations", List['_annotation']),
        ("session_state", '_session_data')
    ]
)

_node = NamedTuple(
    "_node", [
        ("id", str),
        ("title", str),
        ("name", str),
        ("position", Tuple[float, float]),
        ("project_name", str),
        ("qualified_name", str),
        ("version", str),
        ("data", Optional['_data'])
    ]
)

_data = NamedTuple(
    "_data", [
        ("format", str),
        ("data", Union[bytes, str])
    ]
)

_link = NamedTuple(
    "_link", [
        ("id", str),
        ("source_node_id", str),
        ("sink_node_id", str),
        ("source_channel", str),
        ("source_channel_id", str),
        ("sink_channel", str),
        ("sink_channel_id", str),
        ("enabled", bool),
    ]
)

_annotation = NamedTuple(
    "_annotation", [
        ("id", str),
        ("type", str),
        ("params", Union['_text_params', '_arrow_params']),
    ]
)

_text_params = NamedTuple(
    "_text_params", [
        ("geometry", Tuple[float, float, float, float]),
        ("text", str),
        ("font", Dict[str, Any]),
        ("content_type", str),
    ]
)

_arrow_params = NamedTuple(
    "_arrow_params", [
        ("geometry", Tuple[Tuple[float, float], Tuple[float, float]]),
        ("color", str),
    ])

_window_group = NamedTuple(
    "_window_group", [
        ("name", str),
        ("default", bool),
        ("state", List[Tuple[str, bytes]])
    ]
)

_session_data = NamedTuple(
    "_session_data", [
        ("groups", List[_window_group])
    ]
)

DataFormat = Literal["literal", "json", "pickle"]


def parse_ows_etree_v_2_0(tree):
    # type: (ElementTree) -> _scheme
    """
    Parset an xml.etree.ElementTree struct into a intermediate workflow
    representation.
    """
    scheme = tree.getroot()
    version = scheme.get("version")
    nodes, links, annotations = [], [], []

    # First collect all properties
    properties = {}  # type: Dict[str, _data]
    for property in tree.findall("node_properties/properties"):
        node_id = property.get("node_id")  # type: str
        format = property.get("format")
        if version == "2.0" and "data" in property.attrib:
            data_str = property.get("data", default="")
        else:
            data_str = property.text or ""
        properties[node_id] = _data(format, data_str)

    # Collect all nodes
    for node in tree.findall("nodes/node"):
        node_id = node.get("id")
        _px, _py = tuple_eval(node.get("position"))
        nodes.append(
            _node(  # type: ignore
                id=node_id,
                title=node.get("title"),
                name=node.get("name"),
                position=(_px, _py),
                project_name=node.get("project_name"),
                qualified_name=node.get("qualified_name"),
                version=node.get("version", ""),
                data=properties.get(node_id, None)
            )
        )

    for link in tree.findall("links/link"):
        params = _link(
            id=link.get("id"),
            source_node_id=link.get("source_node_id"),
            sink_node_id=link.get("sink_node_id"),
            source_channel=link.get("source_channel"),
            source_channel_id=link.get("source_channel_id", ""),
            sink_channel=link.get("sink_channel"),
            sink_channel_id=link.get("sink_channel_id", ""),
            enabled=link.get("enabled") == "true",
        )
        links.append(params)

    for annot in tree.findall("annotations/*"):
        if annot.tag == "text":
            rect = tuple_eval(annot.get("rect", "0.0, 0.0, 20.0, 20.0"))

            font_family = annot.get("font-family", "").strip()
            font_size = annot.get("font-size", "").strip()

            font = {}  # type: Dict[str, Any]
            if font_family:
                font["family"] = font_family
            if font_size:
                font["size"] = int(font_size)

            content_type = annot.get("type", "text/plain")

            annotation = _annotation(
                id=annot.get("id"),
                type="text",
                params=_text_params(  # type: ignore
                    rect, annot.text or "", font,  content_type),
            )
        elif annot.tag == "arrow":
            start = tuple_eval(annot.get("start", "0, 0"))
            end = tuple_eval(annot.get("end", "0, 0"))
            color = annot.get("fill", "red")
            annotation = _annotation(
                id=annot.get("id"),
                type="arrow",
                params=_arrow_params((start, end), color)  # type: ignore
            )
        else:
            log.warning("Unknown annotation '%s'. Skipping.", annot.tag)
            continue
        annotations.append(annotation)

    window_presets = []

    for window_group in tree.findall("session_state/window_groups/group"):
        name = window_group.get("name")  # type: str
        default = window_group.get("default", "false") == "true"
        state = []
        for state_ in window_group.findall("window_state"):
            node_id = state_.get("node_id")
            text_ = state_.text
            if text_ is not None:
                try:
                    data = base64.decodebytes(text_.encode("ascii"))
                except (binascii.Error, UnicodeDecodeError):
                    data = b''
            else:
                data = b''
            state.append((node_id, data))

        window_presets.append(_window_group(name, default, state))

    session_state = _session_data(window_presets)

    return _scheme(
        version=version,
        title=scheme.get("title", ""),
        description=scheme.get("description"),
        nodes=nodes,
        links=links,
        annotations=annotations,
        session_state=session_state,
    )


class InvalidFormatError(ValueError):
    pass


class UnsupportedFormatVersionError(ValueError):
    pass


def parse_ows_stream(stream):
    # type: (Union[AnyStr, IO]) -> _scheme
    doc = parse(stream)
    scheme_el = doc.getroot()
    if scheme_el.tag != "scheme":
        raise InvalidFormatError(
            "Invalid Orange Workflow Scheme file"
        )
    version = scheme_el.get("version", None)
    if version is None:
        # Check for "widgets" tag - old Orange<2.7 format
        if scheme_el.find("widgets") is not None:
            raise UnsupportedFormatVersionError(
                "Cannot open Orange Workflow Scheme v1.0. This format is no "
                "longer supported"
            )
        else:
            raise InvalidFormatError(
                "Invalid Orange Workflow Scheme file (missing version)."
            )
    if version in {"2.0", "2.1"}:
        return parse_ows_etree_v_2_0(doc)
    else:
        raise UnsupportedFormatVersionError(
            f"Unsupported format version {version}")


def resolve_replaced(scheme_desc: _scheme, registry: WidgetRegistry) -> _scheme:
    widgets = registry.widgets()
    nodes_by_id = {}  # type: Dict[str, _node]
    replacements = {}
    replacements_channels = {}  # type: Dict[str, Tuple[dict, dict]]
    # collect all the replacement mappings
    for desc in widgets:  # type: WidgetDescription
        if desc.replaces:
            for repl_qname in desc.replaces:
                replacements[repl_qname] = desc.qualified_name

        input_repl = {}
        for idesc in desc.inputs or []:  # type: InputSignal
            for repl_qname in idesc.replaces or []:  # type: str
                input_repl[repl_qname] = idesc.name
        output_repl = {}
        for odesc in desc.outputs:  # type: OutputSignal
            for repl_qname in odesc.replaces or []:  # type: str
                output_repl[repl_qname] = odesc.name
        replacements_channels[desc.qualified_name] = (input_repl, output_repl)

    # replace the nodes
    nodes = scheme_desc.nodes
    for i, node in list(enumerate(nodes)):
        if not registry.has_widget(node.qualified_name) and \
                node.qualified_name in replacements:
            qname = replacements[node.qualified_name]
            desc = registry.widget(qname)
            nodes[i] = node._replace(qualified_name=desc.qualified_name,
                                     project_name=desc.project_name)
        nodes_by_id[node.id] = nodes[i]

    # replace links
    links = scheme_desc.links
    for i, link in list(enumerate(links)):
        nsource = nodes_by_id[link.source_node_id]
        nsink = nodes_by_id[link.sink_node_id]

        _, source_rep = replacements_channels.get(
            nsource.qualified_name, ({}, {}))
        sink_rep, _ = replacements_channels.get(
            nsink.qualified_name, ({}, {}))

        if link.source_channel in source_rep:
            link = link._replace(
                source_channel=source_rep[link.source_channel])
        if link.sink_channel in sink_rep:
            link = link._replace(
                sink_channel=sink_rep[link.sink_channel])
        links[i] = link

    return scheme_desc._replace(nodes=nodes, links=links)


def default_serializer(
        node: SchemeNode, data_format: DataFormat = "literal"
) -> tuple[AnyStr, str] | None:
    """Serialize node properties using the specified data format.

    Parameters
    ----------
    node : SchemeNode
        The node whose properties to serialize.
    data_format : DataFormat
        The serialization format to use ('literal', 'json').

    Returns
    -------
    tuple[AnyStr, str] | None
        A tuple of (serialized_data, format) if properties exist,
        None otherwise.

    Raises
    ------
    UnserializableTypeError
        If the properties contain types that cannot be serialized.
    """
    if node.properties:
        return dumps(node.properties, format=data_format), data_format
    else:
        return None


def default_serializer_with_pickle_fallback(
        node: SchemeNode,
        data_format: DataFormat = "literal",
) -> tuple[AnyStr, str] | None:
    """Serialize node properties with pickle fallback.

    Attempts to serialize using the specified format first. If that fails
    due to unsupported types, falls back to unrestricted pickle
    serialization.

    .. warning::
        The pickle fallback is unrestricted: the resulting payloads can
        execute arbitrary code when unpickled. Only produce them for
        trusted destinations; for output that must be safely loadable,
        prefer :attr:`PickleFallback.RESTRICTED` (which validates
        payloads against the restricted deserializer and drops what it
        cannot restore) or :func:`safe_scheme_to_ows_stream`.

    Parameters
    ----------
    node : SchemeNode
        The node whose properties to serialize.
    data_format : DataFormat
        The preferred serialization format ('literal' or 'json').

    Returns
    -------
    tuple[AnyStr, str] | None
        A tuple of (serialized_data, format) if properties exist,
        None otherwise. The format will be 'pickle' if fallback was used.

    Raises
    ------
    UnserializableTypeError
        If neither the primary format nor pickle can serialize the properties.
    UnserializableValueError
        If the properties contain a recursive structure.
    """
    try:
        return default_serializer(node, data_format=data_format)
    except (UnserializableTypeError, UnserializableValueError):
        try:
            data = pickle.dumps(node.properties, protocol=PICKLE_PROTOCOL)
        except pickle.PicklingError:
            raise UnserializableTypeError
        data = base64.encodebytes(data).decode("ascii")
        return data, "pickle"


def unsafe_serializer(
        node: SchemeNode, data_format: DataFormat = "literal"
) -> tuple[AnyStr, str] | None:
    """
    .. warning::
        This serializer should only be used with trusted data sources,
        as the resulting pickle data can execute arbitrary code during
        deserialization.

    Serialize node properties using pickle with unrestricted unpickling.
    """
    return default_serializer_with_pickle_fallback(node, data_format)


DataSerializerType = Callable[[SchemeNode], Optional[Tuple[AnyStr, str]]]


def default_deserializer(payload: str, format: str) -> Any:
    """Deserialize a payload using the specified format.

    Parameters
    ----------
    payload : str
        The serialized data to deserialize.
    format : str
        The format of the payload ('literal' or 'json').

    Returns
    -------
    Any
        The deserialized object.

    Raises
    ------
    UnsupportedFormatError
        If the format is not supported.
    """
    return loads(payload, format)


def default_deserializer_with_pickle_fallback(
        payload: str, format: str, *,
        unpickler_class: type[pickle.Unpickler] | None = None,
        allowed: Collection[str] | None = None
) -> Any:
    """Deserialize a payload with pickle support using restricted unpickling.

    If the format is 'pickle', deserializes using :class:`RestrictedUnpickler`.
    Otherwise, delegates to :func:`default_deserializer`.

    Parameters
    ----------
    payload : str
        The serialized data to deserialize.
    format : str
        The format of the payload ('literal', 'json', or 'pickle').
    unpickler_class : type[pickle.Unpickler] | None
        The Unpickler class to use for pickle data. Defaults to
        :class:`RestrictedUnpickler`. Mutually exclusive with `allowed`.
    allowed : Collection[str], optional
        Fully-qualified type names permitted for unpickling, in addition
        to the default :class:`RestrictedUnpickler` allow list. Only used
        with the default (restricted) unpickler; see
        :attr:`WidgetDescription.allowed_property_types
        <orangecanvas.registry.WidgetDescription.allowed_property_types>`.
        For the policy-driven form, prefer the `pickle_fallback`
        argument of :func:`scheme_load`.

    Returns
    -------
    Any
        The deserialized object.

    Raises
    ------
    UnsafeUnpicklingError
        If the pickle data attempts to load an unsafe type.
    UnsupportedFormatError
        If the format is not supported.
    ValueError
        If `allowed` is combined with a custom `unpickler_class`.
    """
    if format == "pickle":
        if allowed is not None and unpickler_class is not None:
            raise ValueError(
                "'allowed' requires the default RestrictedUnpickler; "
                "do not pass a custom unpickler_class")
        if isinstance(payload, str):
            payload = payload.encode("ascii")
        buff = io.BytesIO(base64.decodebytes(payload))
        if unpickler_class is None:
            unpickler = RestrictedUnpickler(buff, allowed=allowed)
        else:
            unpickler = unpickler_class(buff)
        return unpickler.load()
    else:
        return default_deserializer(payload, format)


def unsafe_deserializer(payload: str, format: str) -> Any:
    """
    .. warning::
        This deserializer should only be used with trusted data sources,
        as pickle data can execute arbitrary code during deserialization.

    Deserialize a payload using pickle with unrestricted unpickling.

    Like :func:`default_deserializer_with_pickle_fallback` but uses
    :class:`pickle.Unpickler` instead of :class:`RestrictedUnpickler`,
    allowing all Python objects to be deserialized.

    Parameters
    ----------
    payload : str
        The serialized data to deserialize.
    format : str
        The format of the payload ('literal', 'json', or 'pickle').

    Returns
    -------
    Any
        The deserialized object.

    Raises
    ------
    UnsupportedFormatError
        If the format is not supported.
    """
    return default_deserializer_with_pickle_fallback(
        payload, format, unpickler_class=pickle.Unpickler
    )

DataDeserializerType = Callable[[AnyStr, str], Any]


def _policy_serializer(policy: PickleFallback) -> DataSerializerType:
    """Return the node property serializer for `policy`.

    :attr:`PickleFallback.RESTRICTED` is not handled here: restricted
    serialization validates payloads against the restricted
    deserializer and is applied to the whole scheme (see
    :func:`scheme_to_interm` and :func:`strip_unsafe_data`), not per
    node.
    """
    if policy is PickleFallback.UNRESTRICTED:
        return unsafe_serializer
    return default_serializer


def _policy_deserializer(
        policy: PickleFallback, desc: WidgetDescription
) -> DataDeserializerType:
    """Return the node property deserializer for `policy` and widget
    description `desc`.

    For :attr:`PickleFallback.RESTRICTED`, the unpickler is bound to
    ``desc.allowed_property_types``.

    .. warning::
        ``allowed_property_types`` is security-critical: types listed there
        can be instantiated during unpickling and may run arbitrary code.
        See :attr:`WidgetDescription.allowed_property_types
        <orangecanvas.registry.WidgetDescription.allowed_property_types>`.
    """
    if policy is PickleFallback.UNRESTRICTED:
        return unsafe_deserializer
    if policy is PickleFallback.RESTRICTED:
        return partial(
            default_deserializer_with_pickle_fallback,
            allowed=desc.allowed_property_types,
        )
    return default_deserializer


class UnsafeDataWarning(DeserializationWarning):
    """Warning emitted when node property data is dropped because it
    cannot be restored with the restricted (safe) deserializer.

    Attributes
    ----------
    node_title : Optional[str]
        Title of the node whose properties were dropped.
    """

    node_title: Optional[str] = None


def strip_unsafe_data(
        desc: _scheme,
        descriptions: Mapping[str, WidgetDescription],
        warning_handler: Optional[Callable[[Warning], None]] = None,
) -> _scheme:
    """Return `desc` with node property data that cannot be safely
    restored removed.

    For every node whose properties are stored in ``pickle`` format,
    the payload is restored with the restricted deserializer
    (``RestrictedUnpickler`` limited to the widget's
    ``allowed_property_types``; :attr:`PickleFallback.RESTRICTED`). If
    the payload cannot be restored, the node's data is set to ``None`` and
    an :class:`UnsafeDataWarning` is emitted through ``warning_handler``.

    Parameters
    ----------
    desc : _scheme
        Intermediate workflow representation.
    descriptions : Mapping[str, WidgetDescription]
        Widget descriptions keyed by qualified name, used to resolve
        ``allowed_property_types``. A node whose qualified name is not
        found is treated as unsafe (its payload is dropped), since its
        allowed types cannot be verified.
    warning_handler : Callable[[Warning], None], optional
        Called with an :class:`UnsafeDataWarning` for each node whose
        data was dropped. Defaults to :func:`default_warning_handler`.

    Returns
    -------
    _scheme
        The stripped scheme.
    """
    if warning_handler is None:
        warning_handler = default_warning_handler

    nodes = []
    for node in desc.nodes:
        data = node.data
        if data is not None and data.format == "pickle":
            w_desc = descriptions.get(node.qualified_name)
            allowed = (
                w_desc.allowed_property_types if w_desc is not None else ()
            )
            deserializer = partial(
                default_deserializer_with_pickle_fallback, allowed=allowed)
            payload = (
                data.data.decode("ascii")
                if isinstance(data.data, bytes) else data.data
            )
            try:
                # Validate the payload.
                _ = deserializer(payload, data.format)
            except Exception as err:  # pylint: disable=broad-except
                warning = UnsafeDataWarning(
                    f"The settings for {node.title!r} contain data "
                    f"that cannot be restored safely ({err})."
                )
                warning.node_title = node.title
                warning_handler(warning)
                node = node._replace(data=None)
        nodes.append(node)
    return desc._replace(nodes=nodes)


def _safe_scheme_to_interm(
        scheme: 'Scheme',
        warning_handler: Optional[Callable[[Warning], None]] = None,
) -> _scheme:
    """Return `scheme` in its intermediate representation containing
    only data that the restricted (safe) deserializer can restore.

    Node properties are serialized with unrestricted serialization;
    payloads that the restricted deserializer cannot restore are then
    dropped (see :func:`strip_unsafe_data`). Nodes whose properties
    cannot be serialized at all are also kept, with empty properties.
    Data loss is reported through ``warning_handler``.
    """
    if warning_handler is None:
        warning_handler = default_warning_handler

    def error_handler(err: Exception) -> None:
        # Degrade per node: the node is kept with empty properties
        # and the data loss is reported.
        node = getattr(err, "node", None)
        if node is not None:
            warning = UnsafeDataWarning(
                f"The settings for {node.title!r} contain data that "
                "cannot be serialized safely."
            )
            warning.node_title = node.title
        else:
            warning = UnsafeDataWarning(
                f"Could not serialize node data ({err}).")
        warning_handler(warning)

    return scheme_to_interm(
        scheme,
        pickle_fallback=PickleFallback.RESTRICTED,
        error_handler=error_handler,
        warning_handler=warning_handler,
    )


def safe_scheme_to_ows_stream(
        scheme: 'Scheme',
        stream: Union[AnyStr, IO[bytes], IO[str]],
        warning_handler: Optional[Callable[[Warning], None]] = None,
        pretty: bool = False,
) -> None:
    """
    Write scheme to a stream in Orange Scheme .ows (v 2.0) format,
    containing only data that can be restored with the restricted
    (safe) deserializer.

    Node properties are serialized with unrestricted serialization;
    payloads that the restricted deserializer cannot restore are then
    dropped (see :func:`strip_unsafe_data`). Nodes whose properties
    cannot be serialized at all are also kept, with empty properties,
    and reported through ``warning_handler``.

    Parameters
    ----------
    scheme : :class:`.Scheme`
        A :class:`.Scheme` instance to serialize.
    stream : file-like object
        A file-like object opened for writing.
    warning_handler : Callable[[Warning], None], optional
        Called with an :class:`UnsafeDataWarning` for each node whose
        data was dropped. Defaults to :func:`default_warning_handler`.
    pretty : bool, optional
        If `True` the output xml will be pretty printed (indented).
    """
    desc = _safe_scheme_to_interm(scheme, warning_handler=warning_handler)

    tree = interm_to_etree_2_0(desc)
    if pretty:
        indent(tree.getroot(), 0)
    tree.write(stream, encoding="utf-8", xml_declaration=True)


def scheme_load(
        scheme: 'Scheme',
        stream: Union[AnyStr, IO[bytes], IO[str]],
        registry: Optional[WidgetRegistry] = None,
        error_handler: Optional[Callable[[Exception], None]] = None,
        warning_handler: Optional[Callable[[Warning], None]] = None,
        data_deserializer: Optional[DataDeserializerType] = None,
        pickle_fallback: PickleFallbackPolicy = None,
) -> 'Scheme':
    """
    Populate a Scheme instance with workflow read from an ows data stream.

    Parameters
    ----------
    scheme : Scheme
        The Scheme instance to populate.
    stream : typing.IO
        A file-like object opened for reading the scheme data.
    registry : WidgetRegistry, optional
        The widget registry to use for resolving widget definitions.
        Defaults to the global registry.
    error_handler : Callable[[Exception], None], optional
        Function called when an error occurs during deserialization.
        By default, re-raises the exception.
    warning_handler : Callable[[Warning], None], optional
        Function called when a warning occurs during deserialization.
        By default, uses :func:`warnings.warn`.
    data_deserializer : Callable[[AnyStr, str], Any], optional
        Function for deserializing node properties, used *as is* for
        every node (no per-widget restriction is applied). Mutually
        exclusive with a non-NONE `pickle_fallback`. Prefer
        `pickle_fallback`, which constructs the deserializer per widget.
    pickle_fallback : PickleFallback or bool, optional
        Pickle policy for node properties (default
        :attr:`PickleFallback.NONE`). With
        :attr:`PickleFallback.RESTRICTED`, pickle payloads are restored
        with :class:`RestrictedUnpickler` limited to each widget's
        ``allowed_property_types``, so only types the widget definition
        declares can be deserialized from pickle data. The legacy
        boolean form maps ``True`` to
        :attr:`PickleFallback.UNRESTRICTED`.

    Raises
    ------
    UnknownWidgetDefinition
        Raised by the default error handler when a widget definition
        cannot be found in the registry.
    """
    policy = _normalize_pickle_fallback(pickle_fallback)
    if data_deserializer is not None and policy is not PickleFallback.NONE:
        raise TypeError("data_deserializer and pickle_fallback are mutually "
                        "exclusive parameters")

    desc = parse_ows_stream(stream)  # type: _scheme

    if registry is None:
        registry = global_registry()

    if error_handler is None:
        def error_handler(exc):
            raise exc

    if warning_handler is None:
        warning_handler = warnings.warn

    desc = resolve_replaced(desc, registry)
    nodes_not_found = []
    nodes = []
    nodes_by_id = {}
    links = []
    annotations = []

    scheme.title = desc.title
    scheme.description = desc.description

    for node_d in desc.nodes:
        try:
            w_desc = registry.widget(node_d.qualified_name)
        except KeyError as ex:
            error_handler(UnknownWidgetDefinition(*ex.args))
            nodes_not_found.append(node_d.id)
        else:
            node = SchemeNode(
                w_desc, title=node_d.title, position=node_d.position)
            data = node_d.data

            if data is not None:
                if data_deserializer is not None:
                    deserializer = data_deserializer
                else:
                    deserializer = _policy_deserializer(policy, w_desc)
                try:
                    properties = deserializer(data.data, data.format)
                except (UnsupportedFormatError, UnsafeUnpicklingError) as err:
                    err.node = node
                    err.args = err.args + (node,)
                    error_handler(err)
                    if isinstance(err, UnsafeUnpicklingError):
                        warning = PickleDataWarning(
                            f"The file contains unsafe pickle data: '{err.name}'. "
                            f"The settings for '{node_d.title}' were not restored."
                        )
                    elif isinstance(err, UnsupportedPickleFormatError):
                        warning = PickleDataWarning(
                            f"The file contains unsafe pickle data. "
                            f"The settings for '{node_d.title}' were not restored."
                        )
                    else:
                        warning = DeserializationWarning(
                            f"Could not load properties for {node.title}",
                        )
                    warning.node = node
                    warning_handler(warning)
                    node.setProperty("__ows_data_deserialization_error", (type(err), err.args))
                except Exception as err:  # pylint: disable=broad-except
                    error_handler(err)
                    warning = DeserializationWarning(
                        f"Could not load properties for {node.title}"
                    )
                    warning.node = node
                    warning_handler(warning)
                    node.setProperty("__ows_data_deserialization_error", (type(err), err.args))
                else:
                    node.properties = properties
            nodes.append(node)
            nodes_by_id[node_d.id] = node

    for link_d in desc.links:
        source_id = link_d.source_node_id
        sink_id = link_d.sink_node_id

        if source_id in nodes_not_found or sink_id in nodes_not_found:
            continue

        source = nodes_by_id[source_id]
        sink = nodes_by_id[sink_id]
        try:
            source_channel = _find_source_channel(source, link_d)
            sink_channel = _find_sink_channel(sink, link_d)
            link = SchemeLink(source, source_channel,
                              sink, sink_channel,
                              enabled=link_d.enabled)
        except (ValueError, IncompatibleChannelTypeError) as ex:
            error_handler(ex)
        else:
            links.append(link)

    for annot_d in desc.annotations:
        params = annot_d.params
        if annot_d.type == "text":
            annot = SchemeTextAnnotation(
                params.geometry, params.text, params.content_type,
                params.font
            )
        elif annot_d.type == "arrow":
            start, end = params.geometry
            annot = SchemeArrowAnnotation(start, end, params.color)

        else:
            log.warning("Ignoring unknown annotation type: %r", annot_d.type)
            continue
        annotations.append(annot)

    for node in nodes:
        scheme.add_node(node)

    for link in links:
        scheme.add_link(link)

    for annot in annotations:
        scheme.add_annotation(annot)

    if desc.session_state.groups:
        groups = []
        for g in desc.session_state.groups:  # type: _window_group
            # resolve node_id -> node
            state = [(nodes_by_id[node_id], data)
                     for node_id, data in g.state if node_id in nodes_by_id]

            groups.append(Scheme.WindowGroup(g.name, g.default, state))
        scheme.set_window_group_presets(groups)
    return scheme


def _find_source_channel(node: SchemeNode, link: _link) -> OutputSignal:
    source_channel: Optional[OutputSignal] = None
    if link.source_channel_id:
        source_channel = findf(
            node.output_channels(),
            lambda c: c.id == link.source_channel_id,
        )
    if source_channel is not None:
        return source_channel
    source_channel = findf(
        node.output_channels(),
        lambda c: c.name == link.source_channel,
    )
    if source_channel is not None:
        return source_channel
    raise ValueError(
        f"{link.source_channel!r} is not a valid output channel "
        f"for {node.description.name!r}."
    )


def _find_sink_channel(node: SchemeNode, link: _link) -> InputSignal:
    sink_channel: Optional[InputSignal] = None
    if link.sink_channel_id:
        sink_channel = findf(
            node.input_channels(),
            lambda c: c.id == link.sink_channel_id,
        )
    if sink_channel is not None:
        return sink_channel
    sink_channel = findf(
        node.input_channels(),
        lambda c: c.name == link.sink_channel,
    )
    if sink_channel is not None:
        return sink_channel
    raise ValueError(
        f"{link.sink_channel!r} is not a valid input channel "
        f"for {node.description.name!r}."
    )


def default_error_handler(err: Exception):
    raise err


def default_warning_handler(err: Warning):
    warnings.warn(err, stacklevel=2)


def scheme_to_interm(
        scheme: 'Scheme',
        data_serializer: Optional[DataSerializerType] = None,
        error_handler: Optional[Callable[[Exception], None]] = None,
        warning_handler: Optional[Callable[[Warning], None]] = None,
        pickle_fallback: PickleFallbackPolicy = None,
) -> _scheme:
    """
    Return a workflow scheme in its intermediate representation for
    serialization.

    Parameters
    ----------
    scheme : Scheme
        The scheme to serialize.
    data_serializer : DataSerializerType, optional
        Serializer used *as is* for every node (no per-widget
        restriction is applied). Mutually exclusive with a non-NONE
        `pickle_fallback`. Prefer `pickle_fallback`, which constructs
        the serializer per widget.
    error_handler : Callable[[Exception], None], optional
        Called for each node whose properties could not be serialized.
        Defaults to re-raising.
    warning_handler : Callable[[Warning], None], optional
        Called for each warning emitted during serialization.
    pickle_fallback : PickleFallback or bool, optional
        Pickle policy for node properties (default
        :attr:`PickleFallback.NONE`). With
        :attr:`PickleFallback.RESTRICTED`, the returned representation
        is limited to data that the restricted deserializer can
        restore: payloads that cannot be restored are dropped (the
        node is kept with empty properties) and reported through
        ``warning_handler``. The legacy boolean form maps ``True`` to
        :attr:`PickleFallback.UNRESTRICTED`.
    """
    node_ids = {}  # type: Dict[SchemeNode, str]
    nodes = []
    links = []
    annotations = []
    window_presets = []

    if warning_handler is None:
        warning_handler = default_warning_handler

    if error_handler is None:
        error_handler = default_error_handler

    policy = _normalize_pickle_fallback(pickle_fallback)
    if data_serializer is not None and policy is not PickleFallback.NONE:
        raise TypeError("data_serializer and pickle_fallback are mutually "
                        "exclusive parameters")

    # Nodes
    for node_id, node in enumerate(scheme.nodes):  # type: SchemeNode
        data_payload = None
        if data_serializer is not None:
            serializer = data_serializer
        elif policy is PickleFallback.RESTRICTED:
            # Serialize unrestricted; payloads that the restricted
            # deserializer cannot restore are dropped below.
            serializer = unsafe_serializer
        else:
            serializer = _policy_serializer(policy)
        try:
            data_payload_ = serializer(node)
        except Exception as err:
            # Attach the node so the error handler can report which
            # node's data could not be serialized.
            setattr(err, "node", node)
            error_handler(err)
        else:
            if data_payload_ is not None:
                data_, format_ = data_payload_
                data_payload = _data(format_, data_)
        desc = node.description
        inode = _node(
            id=str(node_id),
            title=node.title,
            name=node.description.name,
            position=node.position,
            qualified_name=desc.qualified_name,
            project_name=desc.project_name or "",
            version=desc.version or "",
            data=data_payload,
        )
        node_ids[node] = str(node_id)
        nodes.append(inode)

    for link_id, link in enumerate(scheme.links):
        ilink = _link(
            id=str(link_id),
            source_node_id=node_ids[link.source_node],
            source_channel=link.source_channel.name,
            source_channel_id=link.source_channel.id or "",
            sink_node_id=node_ids[link.sink_node],
            sink_channel=link.sink_channel.name,
            sink_channel_id=link.sink_channel.id or "",
            enabled=link.enabled,
        )
        links.append(ilink)

    for annot_id, annot in enumerate(scheme.annotations):
        if isinstance(annot, SchemeTextAnnotation):
            atype = "text"
            params = _text_params(
                geometry=annot.geometry,
                text=annot.text,
                content_type=annot.content_type,
                font={},  # deprecated.
            )
        elif isinstance(annot, SchemeArrowAnnotation):
            atype = "arrow"
            params = _arrow_params(
                geometry=annot.geometry,
                color=annot.color,
            )
        else:
            assert False

        iannot = _annotation(
            str(annot_id), type=atype, params=params,
        )
        annotations.append(iannot)

    for preset in scheme.window_group_presets():  # type: Scheme.WindowGroup
        state = [(node_ids[n], state) for n, state in preset.state]
        window_presets.append(
            _window_group(preset.name, preset.default, state)
        )

    desc = _scheme(
        scheme.title, "2.0", scheme.description, nodes, links, annotations,
        session_state=_session_data(window_presets),
    )
    if policy is PickleFallback.RESTRICTED:
        descriptions = {
            node.description.qualified_name: node.description
            for node in scheme.nodes
        }
        desc = strip_unsafe_data(
            desc, descriptions, warning_handler=warning_handler)
    return desc


def scheme_to_etree_2_0(
        scheme: 'Scheme',
        data_serializer: Optional[DataSerializerType],
        **kwargs
) -> ElementTree:
    """
    Return an `xml.etree.ElementTree` representation of the `scheme`.
    """
    return interm_to_etree_2_0(
        scheme_to_interm(scheme, data_serializer=data_serializer, **kwargs)
    )


def interm_to_etree_2_0(scheme: _scheme) -> ElementTree:
    builder = TreeBuilder(element_factory=Element)
    builder.start(
        "scheme", {
            "version": "2.0",
            "title": scheme.title,
            "description": scheme.description,
        }
    )

    # Nodes
    builder.start("nodes", {})
    for node in scheme.nodes:  # type: _node
        builder.start(
            "node", {
                "id": node.id,
                "name": node.name,
                "qualified_name": node.qualified_name,
                "project_name": node.project_name,
                "version": node.version,
                "title": node.title,
                "position": node.position,
            }
        )
        builder.end("node")

    builder.end("nodes")

    # Links
    builder.start("links", {})
    for link in scheme.links:
        attrs = {
            "id": link.id,
            "source_node_id": link.source_node_id,
            "sink_node_id": link.sink_node_id,
            "source_channel": link.source_channel,
            "sink_channel": link.sink_channel,
            "enabled": "true" if link.enabled else "false",
        }
        if link.source_channel_id:
            attrs["source_channel_id"] = link.source_channel_id
        if link.sink_channel_id:
            attrs["sink_channel_id"] = link.sink_channel_id
        builder.start("link", attrs)
        builder.end("link")
    builder.end("links")

    # Annotations
    builder.start("annotations", {})
    for annotation in scheme.annotations:
        attrs = {"id": annotation.id}
        if annotation.type == "text":
            tag = "text"
            params =  cast(_text_params, annotation.params)
            attrs.update({
                "type": params.content_type,
                "rect": "{!r}, {!r}, {!r}, {!r}".format(*params.geometry)
            })
            data = params.text
        elif annotation.type == "arrow":
            tag = "arrow"
            params = cast(_arrow_params, annotation.params)
            start, end = params.geometry
            attrs.update({
                "start": "{!r}, {!r}".format(*start),
                "end": "{!r}, {!r}".format(*end),
                "fill": params.color
            })
            data = None
        else:
            log.warning("Can't save %r", annotation)
            continue
        builder.start(annotation.type, attrs)
        if data is not None:
            builder.data(data)
        builder.end(tag)

    builder.end("annotations")

    # Node properties/settings
    builder.start("node_properties", {})
    for node in scheme.nodes:
        data = node.data
        if data is not None:
            builder.start(
                "properties", {
                    "node_id": node.id,
                    "format": data.format
                }
            )
            builder.data(data.data)
            builder.end("properties")

    builder.end("node_properties")
    builder.start("session_state", {})
    builder.start("window_groups", {})

    for g in scheme.session_state.groups:  # type: _window_group
        builder.start(
            "group", {"name": g.name, "default": str(g.default).lower()}
        )
        for node_id, data in g.state:
            builder.start("window_state", {"node_id": node_id})
            builder.data(base64.encodebytes(data).decode("ascii"))
            builder.end("window_state")
        builder.end("group")
    builder.end("window_groups")
    builder.end("session_state")
    builder.end("scheme")
    root = builder.close()
    tree = ElementTree(root)
    return tree


def scheme_to_etree(
    scheme: 'Scheme',
    data_format: DataFormat = "literal",
    pickle_fallback: bool = False,
) -> ElementTree:
    warnings.warn(
        "'scheme_to_etree' is deprecated, use 'scheme_to_etree_2_0'",
        DeserializationWarning, stacklevel=2
    )
    if pickle_fallback:
        data_serializer = default_serializer_with_pickle_fallback
    else:
        data_serializer = default_serializer
    data_serializer = partial(data_serializer, data_format=data_format)
    return interm_to_etree_2_0(
        scheme_to_interm(scheme, data_serializer=data_serializer)
    )


def scheme_to_ows_stream(
        scheme, stream, pretty=False,
        pickle_fallback: PickleFallbackPolicy = False,
        data_serializer: Optional[DataSerializerType] = None,
        **kwargs
) -> None:
    """
    Write scheme to a stream in Orange Scheme .ows (v 2.0) format.

    Parameters
    ----------
    scheme : :class:`.Scheme`
        A :class:`.Scheme` instance to serialize.
    stream : file-like object
        A file-like object opened for writing.
    pretty : bool, optional
        If `True` the output xml will be pretty printed (indented).
    pickle_fallback : PickleFallback or bool, optional
        Pickle policy for node properties (default
        :attr:`PickleFallback.NONE`). With
        :attr:`PickleFallback.RESTRICTED`, the output contains only
        data that the restricted deserializer can restore: payloads
        that cannot be restored are dropped (the node is kept with
        empty properties), with the same semantics as
        :func:`safe_scheme_to_ows_stream`. The legacy boolean form
        maps ``True`` to :attr:`PickleFallback.UNRESTRICTED`.
    data_serializer: DataSerializerType, optional
        Data serialization function for scheme node properties, used
        *as is* for every node. Mutually exclusive with a non-NONE
        `pickle_fallback`. Prefer `pickle_fallback`.
    """
    policy = _normalize_pickle_fallback(pickle_fallback)
    if policy is not PickleFallback.NONE and data_serializer is not None:
        raise TypeError("pickle_fallback and data_serializer are mutually "
                        "exclusive parameters")

    if policy is PickleFallback.RESTRICTED:
        # Safe-copy semantics: serialize unrestricted, then drop
        # payloads the restricted deserializer cannot restore.
        tree = interm_to_etree_2_0(_safe_scheme_to_interm(scheme))
    else:
        tree = scheme_to_etree_2_0(
            scheme, data_serializer=data_serializer,
            pickle_fallback=policy, **kwargs)
    if pretty:
        indent(tree.getroot(), 0)
    tree.write(stream, encoding="utf-8", xml_declaration=True)


def indent(element: Element, level: int = 0, indent: str = "\t") -> None:
    """
    Indent an instance of a :class:`Element`. Based on
    (http://effbot.org/zone/element-lib.htm#prettyprint).

    """
    def empty(text):
        return not text or not text.strip()

    def indent_(element, level, last):
        child_count = len(element)

        if child_count:
            if empty(element.text):
                element.text = "\n" + indent * (level + 1)

            if empty(element.tail):
                element.tail = "\n" + indent * (level + (-1 if last else 0))

            for i, child in enumerate(element):
                indent_(child, level + 1, i == child_count - 1)

        else:
            if empty(element.tail):
                element.tail = "\n" + indent * (level + (-1 if last else 0))

    return indent_(element, level, True)


class UnsupportedFormatError(ValueError):
    node: Optional[SchemeNode] = None


class UnsupportedPickleFormatError(UnsupportedFormatError): ...


class UnserializableValueError(ValueError):
    node: Optional[SchemeNode] = None


class UnserializableTypeError(TypeError):
    node: Optional[SchemeNode] = None


def dumps(obj, format: DataFormat = "literal", indent: int = 4):
    """
    Serialize `obj` using `format` ('json' or 'literal') and return its
    string representation.

    Raises
    ------
    TypeError
        If object is not a supported type for serialization format
    ValueError
        If object is a recursive structure
    """
    if format == "literal":
        return literal_dumps(obj, indent=indent)
    elif format == "json":
        try:
            return json.dumps(obj, indent=indent)
        except TypeError as e:
            raise UnserializableTypeError(*e.args) from e
        except ValueError as e:
            raise UnserializableValueError(*e.args) from e
    elif format == "pickle":
        raise UnsupportedPickleFormatError()
    else:
        raise UnsupportedFormatError("Unsupported format %r" % format)


def loads(string, format):
    if format == "literal":
        return literal_eval(string)
    elif format == "json":
        return json.loads(string)
    elif format == "pickle":
        raise UnsupportedPickleFormatError()
    else:
        raise UnsupportedFormatError("Unsupported format %r" % format)


# This is a subset of PyON serialization.
def literal_dumps(obj, indent=None, relaxed_types=True):
    """
    Write obj into a string as a python literal.

    Note
    ----
    :class:`set` objects are not supported as the empty set is not
    representable as a literal.

    Parameters
    ----------
    obj : Any
    indent : Optional[int]
        If not None then it is the indent for the pretty printer.
    relaxed_types : bool
        Relaxed type checking. In addition to exact builtin numeric types,
        the numbers.Integer, numbers.Real are checked and allowed if their
        repr matches that of the builtin.

        .. warning:: The exact type of the values will be lost.

    Returns
    -------
    repr : str
        String representation of `obj`

    See Also
    --------
    ast.literal_eval

    Raises
    ------
    TypeError
        If obj contains non builtin types that cannot be represented as a
        literal value. Non-finite floats (``inf``, ``nan``) also raise
        :exc:`TypeError` (specifically
        :exc:`~.readwrite.UnserializableTypeError`, a subclass of
        ``TypeError``) so that callers such as
        :func:`default_serializer_with_pickle_fallback` can catch them
        and fall back to pickle serialization.

    ValueError
        If obj is a recursive structure.
    """
    memo = {}
    # non compounds
    builtins = {int, float, bool, type(None), str, bytes}
    # sequences
    builtins_seq = {list, tuple}
    # mappings
    builtins_mapping = {dict}

    def check(obj):
        if type(obj) == float and not math.isfinite(obj):
            raise UnserializableTypeError(
                "Non-finite values can not be "
                "serialized as a python literal")

        if type(obj) in builtins:
            return True

        if id(obj) in memo:
            raise ValueError("{0} is a recursive structure".format(obj))

        memo[id(obj)] = obj

        if type(obj) in builtins_seq:
            return all(map(check, obj))
        elif type(obj) in builtins_mapping:
            return all(map(check, chain(obj.keys(), obj.values())))

        raise UnserializableTypeError("{0} can not be serialized as a python"
                                      "literal".format(type(obj)))

    def check_relaxed(obj):
        if isinstance(obj, numbers.Real) and not math.isfinite(obj):
            raise UnserializableTypeError(
                "Non-finite values can not be "
                "serialized as a python literal")

        if type(obj) in builtins:
            return True

        if id(obj) in memo:
            raise UnserializableValueError("{0} is a recursive structure".format(obj))

        memo[id(obj)] = obj

        if type(obj) in builtins_seq:
            return all(map(check_relaxed, obj))
        elif type(obj) in builtins_mapping:
            return all(map(check_relaxed, chain(obj.keys(), obj.values())))

        # numpy.int, uint, ...
        elif isinstance(obj, numbers.Integral):
            if repr(obj) == repr(int(obj)):
                return True
        # numpy.float, ...
        elif isinstance(obj, numbers.Real):
            if repr(obj) == repr(float(obj)):
                return True

        raise UnserializableTypeError("{0} can not be serialized as a python "
                                      "literal".format(type(obj)))

    if relaxed_types:
        check_relaxed(obj)
    else:
        check(obj)

    if indent is not None:
        return pprint.pformat(obj, width=80 * 2, indent=indent, compact=True)
    else:
        return repr(obj)


literal_loads = literal_eval

from .scheme import Scheme  # pylint: disable=wrong-import-position
