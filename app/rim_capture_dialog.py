"""The consent dialog for a rim capture: exact JSON, read-only, with Send / Save / Not now / Never."""

from pathlib import Path
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)

import rim_capture

SENT, SAVED, NOT_NOW, NEVER = "sent", "saved", "not_now", "never"


class CaptureDialog(QDialog):
    """Shows the exact JSON. Nothing leaves the machine until Send is pressed."""

    finished_sending = Signal(str)      # an error message, or "" on success
    choose_file = staticmethod(lambda parent, name: QFileDialog.getSaveFileName(
        parent, "Save rim capture", str(Path.home() / name), "JSON (*.json)")[0])
    sender = staticmethod(rim_capture.send_capture)

    def __init__(self, payload, parent=None, purpose=None):
        super().__init__(parent)
        self.payload = payload
        self.outcome = None
        self.setWindowTitle("Share rim capture")
        self.setMinimumSize(560, 460)
        helps = f"This capture helps confirm {purpose}. " if purpose else "Help support this rim. "
        intro = QLabel(helps + "This is exactly what would be sent: the rim's lighting "
                       "profile and button state, with no serial numbers or file paths. "
                       "The report service sees your IP address like any web request. "
                       "Reports are kept privately by the HIDRelay maintainer. "
                       "Nothing is sent unless you press Send.", wordWrap=True)
        intro.setAccessibleName("Rim capture purpose")
        self.intro = intro
        self.preview = QPlainTextEdit(rim_capture.payload_json(payload), readOnly=True)
        self.preview.setAccessibleName("Rim capture JSON")
        self.status = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.status.setAccessibleName("Rim capture status")
        self.send_button = QPushButton("Send")
        self.save_button = QPushButton("Save to file…")
        self.not_now_button = QPushButton("Not now")
        self.never_button = QPushButton("Never")
        self.never_button.setToolTip("Don't ask again for this rim model.")
        row = QHBoxLayout()
        for button in (self.send_button, self.save_button, self.not_now_button, self.never_button):
            row.addWidget(button)
        layout = QVBoxLayout(self)
        for item in (intro, self.preview, self.status):
            layout.addWidget(item)
        layout.addLayout(row)
        self.send_button.clicked.connect(self.send)
        self.save_button.clicked.connect(self.save)
        self.not_now_button.clicked.connect(lambda: self._close_with(NOT_NOW))
        self.never_button.clicked.connect(lambda: self._close_with(NEVER))
        self.finished_sending.connect(self._sent)

    def _close_with(self, outcome):
        self.outcome = outcome
        self.accept()

    def reject(self):                   # Escape and the close button mean Not now
        self.outcome = self.outcome or NOT_NOW
        super().reject()

    def send(self):
        self.send_button.setEnabled(False)
        self.status.setText("Sending…")

        def work():
            try:
                self.sender(self.payload)
                message = ""
            except rim_capture.CaptureError as error:
                message = str(error)
            except Exception as error:          # never leave the dialog stuck on "Sending…"
                message = f"Sending failed ({type(error).__name__})."
            self.finished_sending.emit(message)

        threading.Thread(target=work, daemon=True).start()

    def _sent(self, error):
        if not error:
            self.status.setText("Sent. Thank you.")
            self._close_with(SENT)
            return
        self.send_button.setEnabled(True)
        self.status.setText(f"{error} Nothing was sent. Use Save to file… to keep the capture "
                            "and share it another way, or try Send again.")

    def save(self):
        path = self.choose_file(self, rim_capture.suggested_filename(self.payload))
        if not path:
            return
        try:
            saved = rim_capture.save_to_file(self.payload, path)
        except rim_capture.CaptureError as error:
            self.status.setText(str(error))
            return
        self.status.setText(f"Saved to {saved}.")
        self.outcome = SAVED
