"""Help → Report a Bug…: describe the problem, then save the report file and send it."""

from PySide6.QtWidgets import (QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QVBoxLayout)


class BugDialog(QDialog):
    """What Happened, Send To (remembered), and what to include and do. Save Report… saves
    the file; the window (see MainWindow.report_bug) then opens the email and the issue."""

    def __init__(self, send_to="", email=True, issue=True):
        super().__init__(None)
        self.setWindowTitle("Report a Bug")
        self.resize(520, 440)
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText(
            "What happened, what you expected, and the steps that cause it.")
        form.addRow("What Happened", self.description)
        self.send_to = QLineEdit(send_to or "")
        self.send_to.setPlaceholderText("name@example.com")
        self.send_to.setToolTip("The email address the report is sent to. Separate several "
                                "addresses with commas.")
        form.addRow("Send To", self.send_to)
        box.addLayout(form)
        self.include_map = QCheckBox("Include the map")
        self.include_map.setToolTip("Device names, addresses and switch settings (passwords "
                                    "removed)")
        self.email = QCheckBox("Open an email with the report attached")
        self.email.setChecked(email)
        self.issue = QCheckBox("Open a GitHub issue")
        self.issue.setChecked(issue)
        self.issue.setToolTip("A new issue on the project's GitHub page, with the description "
                              "filled in. Attach the report file to it.")
        for check in (self.include_map, self.email, self.issue):
            box.addWidget(check)
        note = QLabel("The report file holds the version, the system, the network cards, the "
                      "Errors, the scan log, the event log, the app's log file and the "
                      "settings. Passwords, communities, users and keys are removed.")
        note.setObjectName("emptyDetail")
        note.setWordWrap(True)
        box.addWidget(note)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.save = QPushButton("Save Report…")
        self.save.setDefault(True)
        self.save.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self.save)
        box.addLayout(row)

    def values(self):
        """{"description", "send_to", "include_map", "email", "issue"}."""
        return {"description": self.description.toPlainText().strip(),
                "send_to": self.send_to.text().strip(),
                "include_map": self.include_map.isChecked(),
                "email": self.email.isChecked(),
                "issue": self.issue.isChecked()}
