"""Help → Report a Bug…: describe the problem, then save the report file and send it."""

from PySide6.QtWidgets import QDialog

from .uiload import load_ui


class BugDialog(QDialog):
    """What Happened, Send To (remembered), and what to include and do. Save Report… saves
    the file; the window (see MainWindow.report_bug) then opens the email and the issue."""

    def __init__(self, send_to="", email=True, issue=True):
        super().__init__(None)
        load_ui(self, "bugdialog")  # (ui/bugdialog.ui: edit it in Qt Designer)
        self.send_to.setText(send_to or "")
        self.email.setChecked(email)
        self.issue.setChecked(issue)
        self.cancel_button.clicked.connect(self.reject)
        self.save.clicked.connect(self.accept)

    def values(self):
        """{"description", "send_to", "include_map", "email", "issue"}."""
        return {"description": self.description.toPlainText().strip(),
                "send_to": self.send_to.text().strip(),
                "include_map": self.include_map.isChecked(),
                "email": self.email.isChecked(),
                "issue": self.issue.isChecked()}
