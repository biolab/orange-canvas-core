"""
TrustedWorkflowsManager for CanvasMainWindow.
"""

import os
import hashlib
from typing import IO

from AnyQt.QtCore import Qt, QSettings
from AnyQt.QtWidgets import QMessageBox, QWidget


class TrustedWorkflowsManager:
    """Manages trusted workflow file hashes and related security dialogs.

    Handles computing SHA256 hashes of workflow files, persisting trusted
    hashes in QSettings.
    """
    def __init__(self, parent: QWidget | None =None, tr=None) -> None:
        self._parent = parent
        self._tr = tr if tr is not None else (lambda s: s)

    def _settings(self):
        settings = QSettings()
        settings.beginGroup("mainwindow")
        return settings

    def workflow_file_hash(self, fileobj: IO) -> str:
        """Compute SHA256 hash of file contents."""
        fileobj.seek(0, os.SEEK_SET)
        sha256 = hashlib.sha256()
        while True:
            chunk = fileobj.read(8192)
            if not chunk:
                break
            sha256.update(chunk)
        fileobj.seek(0, os.SEEK_SET)
        return sha256.hexdigest()

    def trusted_hashes(self) -> set[str]:
        """Return the set of trusted workflow file hashes from QSettings."""
        settings = self._settings()
        hashes_list = settings.value(
            "trusted-workflow-hashes", [], type=list
        )
        settings.endGroup()
        return set(hashes_list)

    def add_trusted_hash(self, hash_str: str) -> None:
        """Add a workflow hash to the trusted list in QSettings."""
        settings = self._settings()
        hashes = list(self.trusted_hashes())
        if hash_str not in hashes:
            hashes.append(hash_str)
            settings.setValue("trusted-workflow-hashes", hashes)
        settings.endGroup()

    def is_workflow_file_trusted(self, fileobj: IO) -> bool:
        """Check if the workflow file's hash is in the trusted list."""
        return self.workflow_file_hash(fileobj) in self.trusted_hashes()

    def add_trusted_workflow_file(self, fileobj: IO) -> None:
        """Add the workflow file's hash to the trusted list in QSettings."""
        self.add_trusted_hash(self.workflow_file_hash(fileobj))

    def security_warning_dialog(self) -> QMessageBox:
        """Return a security warning dialog for unsafe workflow files."""
        tr = self._tr
        mbox = QMessageBox(
            icon=QMessageBox.Warning,
            windowTitle=tr("Security Warning"),
            text=tr(
                "This file can contain executable code and can run "
                "arbitrary commands on this computer.<br/>"
                "Would you like to load the unsafe content anyway?"
            ),
            informativeText=tr(
                "Only select <b>Load Unsafe</b> if you trust the source "
                "of the file."
            ),
            textFormat=Qt.RichText,
            standardButtons=QMessageBox.Yes | QMessageBox.No | QMessageBox.Abort,
        )
        mbox.setDefaultButton(QMessageBox.Abort)

        abort = mbox.button(QMessageBox.Abort)
        abort.setText(tr("Don't Open"))
        yes = mbox.button(QMessageBox.Yes)
        yes.setText(tr("Load Unsafe"))
        yes.setToolTip(tr(
            "Load the complete file. Only select this if you trust "
            "the origin of the file."
        ))
        no = mbox.button(QMessageBox.No)
        no.setText(tr("Discard Unsafe Content"))
        no.setToolTip(tr(
            "Load the file only partially, stripping out all the "
            "unsafe content."
        ))
        return mbox

    def save_unsafe_contents_dialog(self) -> QMessageBox:
        """Return dialog for unserializable workflow contents."""
        tr = self._tr
        mb = QMessageBox(
            self._parent, windowTitle=tr("Unserializable Contents"),
            icon=QMessageBox.Warning,
            text=tr(
                "The workflow contains parameters that cannot be "
                "serialized in a safe format.<br/>"
                "Would you like to save a partial workflow anyway?"),
            informativeText=tr(
                "Workflow structure will be saved but some node "
                "parameters will be lost."
            ),
            standardButtons=QMessageBox.Discard | QMessageBox.Save |
                            QMessageBox.Abort
        )
        mb.setEscapeButton(QMessageBox.Abort)
        mb.setDefaultButton(QMessageBox.Save)
        b = mb.button(QMessageBox.Save)
        b.setText(tr("Save Anyway"))
        b.setToolTip(tr(
            "Save the complete workflow using unrestricted pickle. "
            "Loading such a workflow will require explicit user "
            "confirmation because it may execute arbitrary code."))
        b = mb.button(QMessageBox.Discard)
        b.setText(tr("Discard Unserializable Data"))
        b.setToolTip(tr("The saved workflow will not be complete. "
                        "Some parameters will not be restored"))
        mb.setAttribute(Qt.WA_DeleteOnClose)
        return mb
