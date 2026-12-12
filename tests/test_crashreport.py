"""crashreport: a crash noticed, offered on the next start, sent with everything hidden."""

import os
import shutil
import tempfile
import unittest
import zipfile
from urllib.parse import unquote

from dante_mapper import crashreport as cr

DEAD = 999999  # (a process id not running)


class HiderTest(unittest.TestCase):
    def test_hides_addresses_macs_names(self):
        h = cr.Hider(["AMP-MAIN-L", "SW-STAGE"])
        text = h.hide("AMP-MAIN-L 10.0.0.31 00:1D:C1:31:00:01 on SW-STAGE; 10.0.0.31 again, "
                      "127.0.0.1 kept, 255.255.255.0 kept")
        self.assertNotIn("AMP-MAIN-L", text)
        self.assertNotIn("10.0.0.31", text)
        self.assertNotIn("00:1D:C1", text)
        self.assertIn("Device", text)
        self.assertEqual(text.count("192.0.2.1"), 2)  # (the same made-up value each time)
        self.assertIn("02:00:00:00:00:01", text)
        self.assertIn("127.0.0.1", text)
        self.assertIn("255.255.255.0", text)

    def test_hides_home(self):
        h = cr.Hider()
        home = os.path.expanduser("~")
        self.assertNotIn(home, h.hide('File "%s/app/window.py", line 3' % home))


class RunsTest(unittest.TestCase):
    def setUp(self):
        self.where = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.where)

    def write(self, kind, pid, text):
        with open(os.path.join(self.where, "%s-%d.txt" % (kind, pid)), "w") as f:
            f.write(text)

    def test_crash_found(self):
        self.write("running", DEAD, "1.2.3\n1700000000.0\n")
        self.write("fault", DEAD, "Fatal Python error: Segmentation fault\n")
        runs = cr.pending(self.where)
        self.assertEqual(len(runs), 1)
        self.assertTrue(runs[0]["crashed"])
        self.assertEqual(runs[0]["version"], "1.2.3")
        self.assertIn("Segmentation fault", runs[0]["trace"])
        cr.clear(self.where, runs)
        self.assertEqual(cr.pending(self.where), [])

    def test_errors_after_a_normal_quit(self):
        self.write("errors", DEAD, "Traceback ...\nKeyError: 'x'\n")
        runs = cr.pending(self.where)
        self.assertEqual([r["crashed"] for r in runs], [False])

    def test_this_run_not_reported(self):
        watch = cr.Watch(self.where, "1.2.3")
        watch.error("Traceback\nValueError: test")
        self.assertEqual(cr.pending(self.where), [])  # (still running)
        watch.stop()
        names = os.listdir(self.where)
        self.assertEqual(names, ["errors-%d.txt" % os.getpid()])

    def test_report_file_and_issue(self):
        run = {"pid": DEAD, "crashed": True, "version": "1.2.3", "started": None,
               "trace": "File x\nKeyError: 'AMP-MAIN-L at 10.0.0.31'"}
        h = cr.Hider(["AMP-MAIN-L"])
        path = os.path.join(self.where, cr.default_name())
        names = cr.write_zip(path, cr.report_text(run, "1.2.4", ["System: test"]), h,
                             events_csv="Time,Device\n1,AMP-MAIN-L\n")
        self.assertEqual(names, ["crash.txt", "events.csv"])
        with zipfile.ZipFile(path) as z:
            text = "".join(z.read(n).decode() for n in z.namelist())
        self.assertNotIn("AMP-MAIN-L", text)
        self.assertNotIn("10.0.0.31", text)
        url = cr.issue_url("https://github.com/example/app", run, "1.2.4", h)
        self.assertTrue(url.startswith("https://github.com/example/app/issues/new?"))
        self.assertNotIn("AMP-MAIN-L", unquote(url))
        self.assertLess(len(url), 8000)

    def test_merged(self):
        runs = [{"pid": 1, "crashed": False, "version": "1", "started": None, "trace": "a"},
                {"pid": 2, "crashed": True, "version": "2", "started": None, "trace": "b"}]
        run = cr.merged(runs)
        self.assertTrue(run["crashed"])
        self.assertIn("Run 2 (closed unexpectedly)", run["trace"])


if __name__ == "__main__":
    unittest.main()
