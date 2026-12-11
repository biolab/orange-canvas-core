import io
import os
import pickle
import tempfile
from unittest.mock import patch, Mock
from contextlib import contextmanager, ExitStack

from AnyQt.QtGui import QWhatsThisClickedEvent
from AnyQt.QtWidgets import (
    QToolButton, QDialog, QMessageBox, QApplication, QFileDialog
)

from .. import addons
from ..outputview import TextStream
from ..utils.addons import _QueryResult, Installable
from ...scheme import SchemeTextAnnotation, SchemeLink, SchemeNode, Scheme
from ...scheme import readwrite
from ...gui.quickhelp import QuickHelpTipEvent, QuickHelp
from ...utils.shtools import temp_named_file
from ..utils.pickle import swp_name
from ...gui.test import QAppTestCase
from ..canvasmain import CanvasMainWindow
from ..widgettoolbox import WidgetToolBox
from ...registry import tests as registry_tests
from ...registry import (
    WidgetRegistry, WidgetDescription, CategoryDescription, OutputSignal
)
from ..utils.tests.test_trustedworkflows import TestTrustedWorkflowsManager


class MainWindow(CanvasMainWindow):
    _instances = []

    def create_new_window(self):  # type: () -> CanvasMainWindow
        inst = super().create_new_window()
        MainWindow._instances.append(inst)
        return inst


class TestMainWindowBase(QAppTestCase):
    def setUp(self):
        super().setUp()
        self.w = MainWindow()
        self.registry = registry_tests.small_testing_registry()
        self.w.set_widget_registry(self.registry)
        self.clear_trusted_hashes()

    def tearDown(self):
        self.w.clear_swp()
        self.w.deleteLater()
        for w in MainWindow._instances:
            w.deleteLater()
        MainWindow._instances.clear()
        self.clear_trusted_hashes()
        del self.w
        del self.registry
        self.qWait(1)
        super().tearDown()

    @staticmethod
    def clear_trusted_hashes():
        """Delete the trusted workflow hashes from QSettings."""
        TestTrustedWorkflowsManager.clear_trusted_hashes()


class TestMainWindow(TestMainWindowBase):
    def test_create_new_window(self):
        w = self.w
        new = w.create_new_window()
        self.assertIsInstance(new, MainWindow)
        r1 = new.widget_registry
        self.assertEqual(r1.widgets(), self.registry.widgets())

        w.show()
        new.show()

        w.set_scheme_margins_enabled(True)
        new.deleteLater()
        stream = TextStream()
        w.connect_output_stream(stream)

    def test_connect_output_stream(self):
        w = self.w
        stream = TextStream()
        w.connect_output_stream(stream)
        stream.write("Hello")
        self.assertEqual(w.output_view().toPlainText(), "Hello")
        w.disconnect_output_stream(stream)
        stream.write("Bye")
        self.assertEqual(w.output_view().toPlainText(), "Hello")

    def test_create_new_window_streams(self):
        w = self.w
        stream = TextStream()
        w.connect_output_stream(stream)
        new = w.create_new_window()
        stream.write("Hello")
        self.assertEqual(w.output_view().toPlainText(), "Hello")
        self.assertEqual(new.output_view().toPlainText(), "Hello")

    def test_new_window(self):
        w = self.w
        with patch(
            "orangecanvas.application.schemeinfo.SchemeInfoDialog.exec",
        ):
            w.new_workflow_window()

    def test_examples_dialog(self):
        w = self.w
        with patch(
            "orangecanvas.preview.previewdialog.PreviewDialog.exec",
            return_value=QDialog.Rejected,
        ):
            w.examples_dialog()

    def test_create_toolbox(self):
        w = self.w
        toolbox = w.findChild(WidgetToolBox)
        assert isinstance(toolbox, WidgetToolBox)
        wf = w.current_document().scheme()
        grid = toolbox.widget(0)

        button = grid.findChild(QToolButton)  # type: QToolButton
        self.assertEqual(len(wf.nodes), 0)
        button.click()
        self.assertEqual(len(wf.nodes), 1)

    def test_create_category_toolbar(self):
        w = self.w
        dock = w.dock_widget
        dock.setExpanded(False)
        a = w.quick_category.actions()[0]
        with patch(
            "orangecanvas.application.canvastooldock.CategoryPopupMenu.exec",
            return_value=None,
        ):
            w.on_quick_category_action(a)

    def test_recent_list(self):
        w = self.w
        w.clear_recent_schemes()
        w.add_recent_scheme("This one", __file__)
        new = w.create_new_window()
        self.assertEqual(len(new.recent_schemes), 1)
        w.clear_recent_schemes()

    def test_quick_help_events(self):
        w = self.w
        help: QuickHelp = w.dock_help
        html = "<h3>HELLO</h3>"
        ev = QuickHelpTipEvent("", html, priority=QuickHelpTipEvent.Normal)
        QApplication.sendEvent(w, ev)
        self.assertEqual(help.currentText(), "<h3>HELLO</h3>")

    def test_help_requests(self):
        w = self.w
        ev = QWhatsThisClickedEvent('help://search?id=one')
        QApplication.sendEvent(w, ev)


class Obj:
    pass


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

    RestrictedPickler cannot serialize instances of this class even when
    ``_MetaProp`` is in the allow list, because pickling an instance
    consults the metaclass (``type`` of the class) while
    RestrictedUnpickler only consults the class itself. The save-safe-copy
    round-trip (unrestricted dump, restricted reload) validates with the
    unpickler, so such types survive a safe copy.
    """

    def __init__(self, value):
        self.value = value

    def __reduce__(self):
        return (_MetaProp, (self.value,))

    def __eq__(self, other):
        return isinstance(other, _MetaProp) and self.value == other.value


def _registry_with_allowed_types():
    """Registry with a widget allowing _PicklableProp in pickle format."""
    reg = WidgetRegistry()
    reg.register_category(CategoryDescription("Constants"))
    reg.register_widget(
        WidgetDescription(
            name="one",
            id="one",
            qualified_name="one",
            package=__package__,
            outputs=[OutputSignal("value", "int")],
            allowed_property_types=[
                f"{__name__}:_PicklableProp",
                f"{__name__}:_MetaProp",
            ],
        )
    )
    return reg


def _create_payload_marker_file(path):
    """Create a payload marker file at `path`."""
    with open(path, "w", encoding="utf-8") as f:
        f.write("payload executed")


class Payload:
    """Test payload that executes a side effect when unpickled.

    Pickling an instance emits a pickle stream referencing the
    :func:`_create_payload_marker_file` function and the marker path.
    Unpickling calls the function and creates the file at
    ``marker_path``.
    """
    def __init__(self, marker_path: str):
        self.marker_path = marker_path

    def __reduce__(self):
        return (_create_payload_marker_file, (self.marker_path,))


class TestMainWindowLoad(TestMainWindowBase):
    filename = ""

    def setUp(self):
        super().setUp()
        fd, filename = tempfile.mkstemp(suffix=".ows")
        self.file = os.fdopen(fd, "w+b")
        self.filename = filename

    def tearDown(self):
        self.file.close()
        os.remove(self.filename)
        super().tearDown()

    def test_open_example_scheme(self):
        self.file.write(TEST_OWS)
        self.file.flush()
        self.w.open_example_scheme(self.filename)

    def test_open_scheme_file(self):
        self.file.write(TEST_OWS)
        self.file.flush()
        self.w.open_scheme_file(self.filename)

    def test_save(self):
        w = self.w
        w.current_document().setPath(self.filename)
        with patch.object(w, "save_scheme_as") as f:
            w.save_scheme()
            f.assert_not_called()

        w.current_document().setPath("")

        def exec(myself):
            myself.setOption(QFileDialog.DontUseNativeDialog)
            myself.setOption(QFileDialog.DontConfirmOverwrite)
            myself.selectFile(self.filename)
            myself.accept()
            return True

        with (patch("AnyQt.QtWidgets.QFileDialog.exec", exec),
              patch("AnyQt.QtWidgets.QMessageBox.question",
                    new=Mock(return_value=QMessageBox.Yes))):
            w.save_scheme()
            self.assertTrue(os.path.samefile(w.current_document().path(), self.filename))

    def test_save_svg_image(self):
        w = self.w
        scheme = w.current_document().scheme()
        scheme.load_from(io.BytesIO(TEST_OWS), registry=w.widget_registry)
        with patch("AnyQt.QtWidgets.QFileDialog.exec"):
            w.save_as_svg()
            dialog = w.findChild(QFileDialog, "save-as-svg-filedialog")
            dialog.setOption(QFileDialog.DontUseNativeDialog)
            dialog.setOption(QFileDialog.DontConfirmOverwrite)
            dialog.selectFile(self.filename)
            dialog.accept()
        with open(self.filename, "rb") as f:
            contents = f.read()
        self.assertIn(b"<svg", contents)

    @contextmanager
    def patch_messagebox_exec(self, return_value):
        with patch("AnyQt.QtWidgets.QMessageBox.exec",
                   return_value=return_value) as f:
            yield f

    def test_save_unsafe_no_dialog(self):
        """Normal save writes unrestricted pickle without asking."""
        w = self.w
        doc = w.current_document()
        doc.setPath(self.filename)
        node = SchemeNode(self.registry.widget("one"))
        node.properties = {"a": object()}
        doc.addNode(node)

        def contents():
            with open(self.filename, "r", encoding="utf-8") as f:
                return f.read()
        with self.patch_messagebox_exec(
                return_value=QMessageBox.Abort) as f:
            w.save_scheme()
            f.assert_not_called()
            self.assertIn("pickle", contents())

    def test_save_safe_copy_drops_unsafe_data(self):
        """Safe copy omits unserializable data and warns about the loss."""
        w = self.w
        doc = w.current_document()

        # Create two nodes — both with unserializable data
        node1 = SchemeNode(self.registry.widget("one"), title="NodeAlpha")
        node1.properties = {"a": object()}
        doc.addNode(node1)

        node2 = SchemeNode(self.registry.widget("zero"), title="NodeBeta")
        node2.properties = {"b": object()}
        doc.addNode(node2)

        with patch.object(QMessageBox, "exec",
                          return_value=QMessageBox.Ok) as f:
            self.assertTrue(
                w.save_safe_copy_to(doc.scheme(), self.filename))
            f.assert_called()

        # Verify the safe copy doesn't contain pickle
        with open(self.filename, "r", encoding="utf-8") as f:
            contents = f.read()
        self.assertNotIn("pickle", contents)

        # Safe copies are not added to the trusted list.
        self.assertEqual(w._trusted_workflows.trusted_hashes(), set())

    def test_save_safe_copy_uses_allowed_property_types(self):
        """Safe copy keeps properties whose types are in
        allowed_property_types (restricted pickle, no data loss)."""
        w = self.w
        reg = _registry_with_allowed_types()
        w.set_widget_registry(reg)
        doc = w.current_document()
        node = SchemeNode(reg.widget("one"))
        node.properties = {"a": _PicklableProp(42)}
        doc.addNode(node)

        with self.patch_messagebox_exec(
                return_value=QMessageBox.Ok) as mock:
            self.assertTrue(
                w.save_safe_copy_to(doc.scheme(), self.filename))
            # The property was saved, so no data loss warning.
            mock.assert_not_called()

        # The property was serialized as restricted pickle.
        with open(self.filename, "r", encoding="utf-8") as f:
            self.assertIn("pickle", f.read())

        # Reading the file back with the restricted deserializer restores
        # the value (the type is in allowed_property_types).
        scheme = Scheme()
        errors = []
        with open(self.filename, "rb") as f:
            readwrite.scheme_load(
                scheme, f, registry=reg,
                data_deserializer=(
                    readwrite.default_deserializer_with_pickle_fallback
                ),
                error_handler=errors.append,
            )
        self.assertEqual(errors, [])
        self.assertEqual(scheme.nodes[0].properties["a"], _PicklableProp(42))

    def test_save_safe_copy_drops_disallowed_types(self):
        """Safe copy drops properties whose types are not in
        allowed_property_types and warns about the loss."""
        w = self.w
        reg = _registry_with_allowed_types()
        w.set_widget_registry(reg)
        doc = w.current_document()
        node = SchemeNode(reg.widget("one"))
        node.properties = {"a": object()}
        doc.addNode(node)

        with self.patch_messagebox_exec(
                return_value=QMessageBox.Ok) as mock:
            self.assertTrue(
                w.save_safe_copy_to(doc.scheme(), self.filename))
            # The data loss warning was shown.
            mock.assert_called_once()

        # No pickle data was written.
        with open(self.filename, "r", encoding="utf-8") as f:
            self.assertNotIn("pickle", f.read())

        # The node is preserved but its properties were dropped.
        scheme = Scheme()
        with open(self.filename, "rb") as f:
            readwrite.scheme_load(
                scheme, f, registry=reg,
                data_deserializer=(
                    readwrite.default_deserializer_with_pickle_fallback
                ),
            )
        self.assertEqual(len(scheme.nodes), 1)
        self.assertEqual(scheme.nodes[0].properties, {})

    def test_save_safe_copy_keeps_custom_metaclass_types(self):
        """Safe copy keeps properties of classes with a custom metaclass
        whose name is in allowed_property_types.

        RestrictedPickler cannot serialize such types (pickling an instance
        consults the metaclass, which is not in the allow list), but the
        save-safe-copy round-trip validates with the restricted unpickler,
        which only consults the class name.
        """
        w = self.w
        reg = _registry_with_allowed_types()
        w.set_widget_registry(reg)
        doc = w.current_document()
        node = SchemeNode(reg.widget("one"))
        node.properties = {"a": _MetaProp(42)}
        doc.addNode(node)

        with self.patch_messagebox_exec(
                return_value=QMessageBox.Ok) as mock:
            self.assertTrue(
                w.save_safe_copy_to(doc.scheme(), self.filename))
            # The property was saved, so no data loss warning.
            mock.assert_not_called()

        # Reading the file back with the restricted deserializer restores
        # the value (the class name is in allowed_property_types).
        scheme = Scheme()
        errors = []
        with open(self.filename, "rb") as f:
            readwrite.scheme_load(
                scheme, f, registry=reg,
                data_deserializer=(
                    readwrite.default_deserializer_with_pickle_fallback
                ),
                error_handler=errors.append,
            )
        self.assertEqual(errors, [])
        self.assertEqual(scheme.nodes[0].properties["a"], _MetaProp(42))

    def test_load_unsafe_ask(self):
        w = self.w
        workflow = Scheme()
        node = SchemeNode(self.registry.widget("one"))
        node.properties = {"a": Obj()}
        workflow.add_node(node)
        with open(self.filename, "wb") as f:
            workflow.save_to(f, pickle_fallback=True)

        with self.patch_messagebox_exec(QMessageBox.Abort) as f:
            w.load_scheme(self.filename)
            f.assert_called_with()
            self.assertEqual(len(w.current_document().scheme().nodes), 0)
            self.assertTrue(w.is_transient())

        with self.patch_messagebox_exec(return_value=QMessageBox.No) as f:
            w.load_scheme(self.filename)
            f.assert_called_with()
            workflow = w.current_document().scheme()
            self.assertEqual(len(workflow.nodes), 1)
            self.assertEqual(workflow.nodes[0].properties, {})

        with self.patch_messagebox_exec(QMessageBox.Yes) as f:
            w.load_scheme(self.filename)
            f.assert_called_with()
            workflow = w.current_document().scheme()
            self.assertEqual(len(workflow.nodes), 1)
            self.assertEqual(workflow.nodes[0].properties["a"].__class__, Obj)

    def test_load_unsafe_state_message(self):
        """Verify that nodes show specific error messages after restricted load."""
        w = self.w
        workflow = Scheme()
        node = SchemeNode(self.registry.widget("one"))
        node.properties = {"a": Obj()}
        workflow.add_node(node)

        with open(self.filename, "wb") as f:
            workflow.save_to(f, pickle_fallback=True)

        # Load in restricted mode (user says No to unsafe)
        with self.patch_messagebox_exec(return_value=QMessageBox.No):
            w.load_scheme(self.filename)

        workflow = w.current_document().scheme()
        self.assertEqual(len(workflow.nodes), 1)
        loaded_node = workflow.nodes[0]
        # Properties should be empty (not restored)
        self.assertEqual(loaded_node.properties, {})
        # State message should mention the specific issue
        msg = loaded_node.state_message("-properties-restore-error-data")
        self.assertIsNotNone(msg)
        self.assertIn("settings", msg.contents.lower())

    def write_unsafe_scheme(self, title="unsafe"):
        """Write a scheme with unsafe pickle data to ``self.filename``."""
        workflow = Scheme()
        node = SchemeNode(self.registry.widget("one"), title=title)
        node.properties = {"a": Obj()}
        workflow.add_node(node)
        with open(self.filename, "wb") as f:
            workflow.save_to(f, pickle_fallback=True)

    def test_load_unsafe_no_does_not_trust(self):
        """Answering 'No' must not add the file to the trusted list."""
        w = self.w
        self.write_unsafe_scheme()

        with self.patch_messagebox_exec(QMessageBox.No):
            w.load_scheme(self.filename)
        self.assertEqual(w._trusted_workflows.trusted_hashes(), set())

        # The file is still untrusted, so the dialog appears again.
        with self.patch_messagebox_exec(QMessageBox.No) as mock:
            w.load_scheme(self.filename)
            mock.assert_called()

    def test_load_unsafe_abort_does_not_trust(self):
        """Answering 'Abort' must not add the file to the trusted list."""
        w = self.w
        self.write_unsafe_scheme()

        with self.patch_messagebox_exec(QMessageBox.Abort):
            w.load_scheme(self.filename)
        self.assertEqual(w._trusted_workflows.trusted_hashes(), set())
        # The workflow was not loaded at all.
        self.assertEqual(len(w.current_document().scheme().nodes), 0)
        self.assertTrue(w.is_transient())

        # The file is still untrusted, so the dialog appears again.
        with self.patch_messagebox_exec(QMessageBox.Abort) as mock:
            w.load_scheme(self.filename)
            mock.assert_called()

    def test_trusted_workflow_yes_persists_hash(self):
        """Answering 'Yes' trusts the file; a reload skips the dialog."""
        w = self.w
        self.write_unsafe_scheme()

        with open(self.filename, "rb") as f:
            file_hash = w._trusted_workflows.workflow_file_hash(f)

        # First load: the user explicitly approves the unsafe contents.
        with self.patch_messagebox_exec(QMessageBox.Yes):
            w.load_scheme(self.filename)
        self.assertIn(file_hash, w._trusted_workflows.trusted_hashes())
        props = w.current_document().scheme().nodes[0].properties
        self.assertIsInstance(props.get("a"), Obj)

        # Second load: the hash is trusted, so no dialog is shown and
        # the data is restored without further confirmation.
        with self.patch_messagebox_exec(
            return_value=QMessageBox.Abort
        ) as mock:
            w.load_scheme(self.filename)
            mock.assert_not_called()
        props = w.current_document().scheme().nodes[0].properties
        self.assertIsInstance(props.get("a"), Obj)

    def test_trusted_hash_invalidated_by_modification(self):
        """Modifying a trusted file revokes the trust."""
        w = self.w
        self.write_unsafe_scheme(title="original")

        with self.patch_messagebox_exec(QMessageBox.Yes):
            w.load_scheme(self.filename)
        self.assertTrue(w._trusted_workflows.trusted_hashes())

        # Rewrite the file with different contents -> different hash.
        self.write_unsafe_scheme(title="modified")

        # The file is no longer trusted: the dialog is shown again.
        with self.patch_messagebox_exec(QMessageBox.No) as mock:
            w.load_scheme(self.filename)
            mock.assert_called()

    def test_save_auto_trusts_saved_workflow(self):
        """Saving a workflow with unsafe contents trusts it for reloading."""
        w = self.w
        doc = w.current_document()
        doc.setPath(self.filename)
        node = SchemeNode(self.registry.widget("one"))
        node.properties = {"a": object()}
        doc.addNode(node)

        w.save_scheme()

        with open(self.filename, "rb") as f:
            file_hash = w._trusted_workflows.workflow_file_hash(f)
        self.assertIn(file_hash, w._trusted_workflows.trusted_hashes())

        # Reloading the saved file requires no confirmation.
        with self.patch_messagebox_exec(
            return_value=QMessageBox.Abort
        ) as mock:
            w.load_scheme(self.filename)
            mock.assert_not_called()
        props = w.current_document().scheme().nodes[0].properties
        self.assertIn("a", props)

    def test_save_over_invalidates_previous_hash(self):
        """Re-saving to the same file revokes trust in the old contents."""
        w = self.w
        doc = w.current_document()
        doc.setPath(self.filename)
        node = SchemeNode(self.registry.widget("one"))
        node.properties = {"a": object()}
        doc.addNode(node)

        w.save_scheme()
        with open(self.filename, "rb") as f:
            first_hash = w._trusted_workflows.workflow_file_hash(f)
        self.assertIn(first_hash, w._trusted_workflows.trusted_hashes())

        # Overwrite the same file with different contents.
        doc.addNode(SchemeNode(self.registry.widget("zero")))
        w.save_scheme()
        with open(self.filename, "rb") as f:
            second_hash = w._trusted_workflows.workflow_file_hash(f)

        # The hash of the overwritten contents is no longer trusted,
        # only the new one is.
        self.assertNotIn(first_hash, w._trusted_workflows.trusted_hashes())
        self.assertIn(second_hash, w._trusted_workflows.trusted_hashes())

        # Reloading the re-saved file requires no confirmation.
        with self.patch_messagebox_exec(
                return_value=QMessageBox.Abort) as mock:
            w.load_scheme(self.filename)
            mock.assert_not_called()

    def test_load_ows_payload_not_executed(self):
        """A malicious pickle payload in a .ows file must never execute."""
        w = self.w
        marker = os.path.join(tempfile.gettempdir(), "orange-ows-rce-marker")
        try:
            workflow = Scheme()
            node = SchemeNode(self.registry.widget("one"), title="evil")
            node.properties = {"a": Payload(marker)}
            workflow.add_node(node)
            with open(self.filename, "wb") as f:
                workflow.save_to(f, pickle_fallback=True)

            # Abort: nothing is loaded, nothing executes.
            with self.patch_messagebox_exec(QMessageBox.Abort):
                w.load_scheme(self.filename)
            self.assertFalse(os.path.exists(marker))

            # No: the structure is loaded but the unsafe settings are
            # discarded -- without executing the payload.
            with self.patch_messagebox_exec(QMessageBox.No):
                w.load_scheme(self.filename)
            self.assertFalse(
                os.path.exists(marker),
                msg="malicious .ows payload was executed during load",
            )
            nodes = w.current_document().scheme().nodes
            self.assertEqual(len(nodes), 1)
            self.assertEqual(nodes[0].properties, {})
        finally:
            if os.path.exists(marker):
                os.remove(marker)

    def test_load_swp_payload_not_executed(self):
        """A malicious SWP payload must never execute during load."""
        w = self.w
        marker = os.path.join(tempfile.gettempdir(), "orange-swp-rce-marker")
        es = ExitStack()
        with (es, temp_named_file("", delete=False) as tf):
            @es.callback
            def cleanup():
                if os.path.exists(marker):
                    os.remove(marker)
                if os.path.exists(tf):
                    os.remove(tf)

            with open(tf, "wb") as f:
                pickle.dump(({}, [Payload(marker)]), f)

            # Sanity check: the payload is live -- unrestricted
            # unpickling executes it and creates the marker file.
            with open(tf, "rb") as f:
                pickle.loads(f.read())
            self.assertTrue(os.path.exists(marker))
            os.remove(marker)

            with self.patch_messagebox_exec(QMessageBox.Ok):
                w.load_swp_from(tf)

            # The restricted unpickler must have blocked the payload...
            self.assertFalse(
                os.path.exists(marker),
                msg="malicious SWP payload was executed during load",
            )
            # ...and the corrupted swp file should have been deleted.
            self.assertFalse(os.path.exists(tf))

    def test_save_swp(self):
        w = self.w
        swpname = swp_name(w)

        with patch.object(w, "save_swp_to") as f:
            w.save_swp()
            f.assert_not_called()

        desc = self.registry.widgets()[0]
        w.current_document().createNewNode(desc)

        w = self.w
        with patch.object(w, "save_swp_to") as f:
            w.save_swp()
            f.assert_called_with(swpname)

        w.clear_swp()

    def test_load_swp(self):
        w = self.w
        swpname = swp_name(w)

        w2 = MainWindow()
        w2.set_widget_registry(self.registry)

        with patch.object(w2, "load_swp_from") as f:
            w2.load_swp()
            f.assert_not_called()

        desc = self.registry.widgets()[0]
        w.current_document().createNewNode(desc)

        from orangecanvas.application.utils.pickle import canvas_scratch_name_memo as memo
        memo.clear()

        with patch.object(w2, "load_swp_from") as f:
            w2.load_swp()
            f.assert_called_with(swpname)

        w2.clear_swp()
        del w2

    def test_dont_load_swp_on_new_window(self):
        w = self.w
        desc = self.registry.widgets()[0]
        w.current_document().createNewNode(desc)

        with patch.object(CanvasMainWindow, 'ask_load_swp', self.fail):
            w.new_workflow_window()

    def test_swp_functionality(self):
        w = self.w
        w2 = MainWindow()
        w2.set_widget_registry(self.registry)

        def test(predicate):
            _, tf = tempfile.mkstemp()
            w.save_swp_to(tf)
            w2.load_swp_from(tf)
            predicate()
            w.scheme_widget.setModified(False)

        # test widget add
        desc = self.registry.widget('zero')
        node = w.current_document().createNewNode(desc)
        node.properties['dummy'] = 0

        test(lambda:
             self.assertEqual(w2.scheme_widget.scheme().nodes[0].properties['dummy'], 0))
        w2_node = w2.scheme_widget.scheme().nodes[0]

        # test widget change properties
        node.properties['dummy'] = 1
        test(lambda:
             self.assertEqual(w2_node.properties['dummy'], 1))

        desc = self.registry.widget('add')
        node2 = w.current_document().createNewNode(desc)
        link = SchemeLink(node, node.output_channels()[0], node2, node2.input_channels()[0])
        # test link add
        w.current_document().addLink(link)
        test(lambda:
             self.assertTrue(w2.scheme_widget.scheme().links))

        # test link remove
        w.current_document().removeLink(link)
        test(lambda:
             self.assertFalse(w2.scheme_widget.scheme().links))

        # test widget remove
        w.scheme_widget.removeNode(node)
        w.scheme_widget.removeNode(node2)
        test(lambda:
             self.assertFalse(w2.scheme_widget.scheme().nodes))

        # test annotation add
        a = SchemeTextAnnotation((200, 300, 50, 20), "text")
        w.current_document().addAnnotation(a)
        test(lambda:
             self.assertTrue(w2.scheme_widget.scheme().annotations))

        # test annotation remove
        w.current_document().removeAnnotation(a)
        test(lambda:
             self.assertFalse(w2.scheme_widget.scheme().annotations))

    def test_load_swp_restricted_unpickler(self):
        """Verify that SWP loading uses restricted unpickling by default."""
        from orangecanvas.utils.pickle import UnsafeUnpicklingError
        from orangecanvas.application.utils.pickle import (
            RestrictedApplicationUnpickler
        )

        # RestrictedApplicationUnpickler should block os.system
        data = pickle.dumps(os.system)
        with self.assertRaises(UnsafeUnpicklingError):
            RestrictedApplicationUnpickler(io.BytesIO(data), Mock()).load()

        # But it should allow basic builtins
        result = RestrictedApplicationUnpickler(
            io.BytesIO(pickle.dumps([1, "hello", {"key": True}])), Mock()
        ).load()
        self.assertEqual(result, [1, "hello", {"key": True}])

    def test_load_swp_blocked_by_default(self):
        """Verify that SWP files with unsafe types are blocked by default."""
        w = self.w
        es = ExitStack()
        with (es, temp_named_file("", delete=False) as tf):
            # The load_swp should itself delete tf. But if anything goes wrong.
            @es.callback
            def cleanup():
                if os.path.exists(tf):
                    os.remove(tf)

            with open(tf, "wb") as f:
                # Use standard pickle to create the malicious SWP file
                pickle.dump(({"os.system": os.system}, []), f)

            # Loading should fail with an error message box
            with self.patch_messagebox_exec(QMessageBox.Ok) as mock:
                w.load_swp_from(tf)
                # The malicious data was not loaded
                properties = w.scheme_widget.uncleanProperties()
                self.assertFalse(any("os.system" in str(node) for node in properties))
                mock.assert_called_once()
                self.assertFalse(os.path.exists(tf))

    def test_open_ows_req(self):
        w = self.w
        with temp_named_file(TEST_OWS_REQ.decode()) as f:
            with patch("AnyQt.QtWidgets.QMessageBox.exec",
                       return_value=QMessageBox.Ignore):
                w.load_scheme(f)
                self.assertEqual(w.current_document().path(), f)

            with patch("AnyQt.QtWidgets.QMessageBox.exec",
                       return_value=QMessageBox.Abort):
                w.load_scheme(f)
                self.assertEqual(w.current_document().path(), f)

    def test_install_requirements_dialog(self):
        def query(names):
            return [
                _QueryResult(name, Installable(name, "0.0", "", "", "", []))
                for name in names
            ]

        w = self.w
        with patch.object(addons, "query_pypi", query), \
             patch.object(addons.AddonManagerDialog, "exec",
                          return_value=QDialog.Rejected):
            w.install_requirements(["uber-package-shiny", "spasm"])

    def test_load_unsupported_format(self):
        w = self.w
        workflow = w.current_document().scheme()
        with temp_named_file('<scheme version="99.9"></scheme>') as fname, \
                patch.object(QMessageBox, "open", lambda self: None):
            w.load_scheme(fname)
            self.assertIs(w.current_document().scheme(), workflow)
            dlg = w.findChild(QMessageBox)
            self.assertIsNotNone(dlg)
            self.assertIn("99.9", dlg.detailedText())
            dlg.done(QMessageBox.Ok)


TEST_OWS = b"""\
<?xml version='1.0' encoding='utf-8'?>
<scheme description="" title="" version="2.0">
    <nodes>
        <node id="0" name="zero" position="(0, 0)" qualified_name="zero" />
        <node id="1" name="one" position="(0, 0)" qualified_name="one" />
        <node id="2" name="add" position="(0, 0)" qualified_name="add" />
        <node id="3" name="negate" position="(0, 0)" qualified_name="negate" />
    </nodes>
    <links>
        <link enabled="true" id="0" sink_channel="left"
              sink_node_id="2" source_channel="value" source_node_id="0" />
        <link enabled="true" id="1" sink_channel="right" sink_node_id="2"
              source_channel="value" source_node_id="1" />
        <link enabled="true" id="2" sink_channel="value" sink_node_id="3"
              source_channel="result" source_node_id="2" />
    </links>
    <annotations>
        <arrow end="(10, 10)" fill="red" id="0" start="(0, 0)" />
        <text id="1" rect="(0, 100, 200, 200)" type="text/plain">$$</text>
    </annotations>
</scheme>
"""

TEST_OWS_REQ = b"""\
<?xml version='1.0' encoding='utf-8'?>
<scheme description="" title="" version="2.0">
    <nodes>
        <node id="0" name="zero" position="(0, 0)" qualified_name="zero"
              project_name="foo" />
        <node id="1" name="one" position="(0, 0)" qualified_name="one"
              project_name="foo" />
        <node id="2" name="add" position="(0, 0)" qualified_name="add"
              project_name="foo" />
        <node id="3" name="negate" position="(0, 0)" qualified_name="negate"
              project_name="foo" />
    </nodes>
    <links>
        <link enabled="true" id="0" sink_channel="left"
              sink_node_id="2" source_channel="value" source_node_id="0" />
        <link enabled="true" id="1" sink_channel="right" sink_node_id="2"
              source_channel="value" source_node_id="1" />
        <link enabled="true" id="2" sink_channel="value" sink_node_id="3"
              source_channel="result" source_node_id="2" />
    </links>
    <annotations>
        <arrow end="(10, 10)" fill="red" id="0" start="(0, 0)" />
        <text id="1" rect="(0, 100, 200, 200)" type="text/plain">$$</text>
    </annotations>
</scheme>
"""
