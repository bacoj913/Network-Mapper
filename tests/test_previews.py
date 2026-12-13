"""Live preview (dante_mapper/gui/preview.py): every window in the list opens on its own with
the demo network, and VS Code's Live Preview task lists the same windows."""

import contextlib
import io
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtWidgets import QApplication  # noqa: E402

from dante_mapper.gui import preview, previews  # noqa: E402

APP = QApplication.instance() or QApplication([])
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


class PreviewTest(unittest.TestCase):
    def test_each_opens(self):
        old = os.environ.get("NM_PREVIEW_MAP")
        os.environ["NM_PREVIEW_MAP"] = os.path.join(ROOT, "no-such-map.nmmap")  # (the demo)
        try:
            for name, cls in previews.PREVIEWS.items():
                with self.subTest(name):
                    w = cls()
                    self.assertIsNotNone(w.shown)
                    w.deleteLater()
        finally:
            if old is None:
                os.environ.pop("NM_PREVIEW_MAP", None)
            else:
                os.environ["NM_PREVIEW_MAP"] = old

    def test_task_lists_them(self):
        with open(os.path.join(ROOT, ".vscode", "tasks.json"), encoding="utf-8") as f:
            tasks = json.loads(re.sub(r"^\s*//.*$", "", f.read(), flags=re.M))
        options = next(i for i in tasks["inputs"] if i["id"] == "previewWindow")["options"]
        self.assertEqual(options, list(previews.PREVIEWS))

    def test_launcher(self):
        self.assertEqual(preview.main(["--list"]), 0)
        with contextlib.redirect_stdout(io.StringIO()) as out:  # (its message, not shown)
            self.assertEqual(preview.main(["No Such Window"]), 2)
        self.assertIn("No window 'No Such Window'", out.getvalue())


if __name__ == "__main__":
    unittest.main()
