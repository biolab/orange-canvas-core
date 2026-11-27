"""
TrustedWorkflowsManager for CanvasMainWindow.
"""

import hashlib
import os
from typing import IO

from AnyQt.QtCore import Qt, QSettings
from AnyQt.QtWidgets import QMessageBox, QWidget

from ...utils.settings import QSettings_readArray, QSettings_writeArray


class TrustedWorkflowsManager:
    """Manages trusted workflow file hashes and related security dialogs.

    Handles computing SHA256 hashes of workflow files, persisting trusted
    hashes in QSettings.

    The trusted list is capped at `MAX_TRUSTED_HASHES` entries; when it
    overflows, the oldest entries are discarded first. Each hash is stored
    together with the file path it was recorded from, so that the hash of
    an overwritten workflow file can be invalidated when the file is
    saved again.
    """
    #: Maximum number of trusted workflow hashes kept in QSettings.
    MAX_TRUSTED_HASHES = 100

    def __init__(self, parent: QWidget | None = None, tr=None) -> None:
        self._parent = parent
        self._tr = tr if tr is not None else (lambda s: s)

    def _settings(self):
        settings = QSettings()
        settings.beginGroup("security.trusted-workflows")
        return settings

    def workflow_file_hash(self, fileobj: IO) -> str:
        """Compute SHA256 hash of file contents.

        The stream must be seekable; its position is restored on return.
        """
        pos = fileobj.tell()
        fileobj.seek(0, os.SEEK_SET)
        sha256 = hashlib.sha256()
        while True:
            chunk = fileobj.read(8192)
            if not chunk:
                break
            sha256.update(chunk)
        fileobj.seek(pos, os.SEEK_SET)
        return sha256.hexdigest()

    @staticmethod
    def _normalize_path(path: str | None) -> str:
        """Normalize a file path for consistent storage and comparison."""
        if not path:
            return ""
        return os.path.normcase(os.path.abspath(path))

    def _load_entries(self) -> list[dict]:
        """Return the stored `{"hash", "path"}` entries in insertion order.

        Entries stored without an associated file path are returned with
        an empty path (the scheme default).
        """
        settings = self._settings()
        entries = QSettings_readArray(
            settings, "items", {"hash": str, "path": (str, "")},
        )
        settings.endGroup()
        return entries

    def _save_entries(self, entries: list[dict]) -> None:
        """Persist the `{"hash", "path"}` entries to QSettings."""
        settings = self._settings()
        QSettings_writeArray(settings, "items", entries)
        settings.endGroup()

    def trusted_hashes(self) -> set[str]:
        """Return the set of trusted workflow file hashes from QSettings."""
        return {entry["hash"] for entry in self._load_entries()}

    def add_trusted_hash(
            self, hash_str: str, path: str | None = None) -> None:
        """Add a workflow hash to the trusted list in QSettings.

        If `path` is given, a previously stored hash recorded for the same
        path is removed first: the file has been overwritten, so its old
        contents are no longer trusted. The trusted list is capped at
        `MAX_TRUSTED_HASHES` entries; when it overflows, the oldest
        entries are discarded first.
        """
        norm_path = self._normalize_path(path)
        entries = self._load_entries()
        if norm_path:
            # Invalidate the hash of the workflow file being overwritten.
            entries = [e for e in entries if e["path"] != norm_path]
        # Deduplicate by hash (the most recent record wins).
        entries = [e for e in entries if e["hash"] != hash_str]
        entries.append({"hash": hash_str, "path": norm_path})
        if len(entries) > self.MAX_TRUSTED_HASHES:
            entries = entries[-self.MAX_TRUSTED_HASHES:]
        self._save_entries(entries)

    def security_warning_dialog(self) -> QMessageBox:
        """Return a security warning dialog for unsafe workflow files."""
        tr = self._tr
        mbox = QMessageBox(
            self._parent,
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
            standardButtons=(
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Abort
            ),
        )
        mbox.setDefaultButton(QMessageBox.Abort)
        mbox.setEscapeButton(QMessageBox.Abort)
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
            standardButtons=(
                QMessageBox.Discard | QMessageBox.Save | QMessageBox.Abort
            ),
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
