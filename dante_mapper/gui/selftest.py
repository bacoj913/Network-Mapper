"""The app's build check (--selftest PICTURE.png): open the window on the demo network, then on
a 270-device, 20-switch network, check the drawing, and save a picture of each. Exits 1 if
anything is wrong. Run with QT_QPA_PLATFORM=offscreen on a machine without a screen."""

import json
import tempfile
import time

from PySide6.QtCore import QCoreApplication, QSettings

from .. import demo, engine, layout, topology
from . import mapview, window as W


def _wait(app, condition, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    return False


def _drawing_problems(win):
    problems = layout.check(win.view.map.layout)
    rows = win.view.map.rows
    shown = {d["id"] for d in win.model["devices"]
             if win.act_other.isChecked() or d["kind"] not in layout.HIDDEN_KINDS}
    missing = shown - set(rows)
    if missing:
        problems.append("devices not drawn: %s" % sorted(missing)[:5])
    for item in rows.values():
        if not isinstance(item, mapview.RowItem):
            problems.append("bad row item")
    return problems


def run(app, options, png):
    # Never touch the real settings: use a throwaway place for them.
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tempfile.mkdtemp())
    report = {}
    win = W.MainWindow({"demo": True})
    win.resize(1440, 900)
    win.show()
    win.set_engine(engine.LocalEngine(), "Self-test")
    ok = _wait(app, lambda: win.model is not None, 20)
    report["demo_loaded"] = ok
    problems = []
    if ok:
        _wait(app, lambda: False, 0.5)
        first = next(d for d in win.model["devices"] if d.get("identify"))
        win.select("device", first["id"])
        app.processEvents()
        problems += _drawing_problems(win)
        win.grab().save(png)
        report["demo_devices"] = len(win.view.map.rows)
    win.engine = None  # no more polling: show our own map from here on
    large = topology.build(demo.large())
    win.set_model(large)
    win.view.fit()
    _wait(app, lambda: False, 0.5)
    big = _drawing_problems(win)
    problems += big
    report["large_devices"] = len(win.view.map.rows)
    report["large_switches"] = sum(1 for h in win.view.map.layout.hubs if not h.cloud)
    win.grab().save(png.replace(".png", "-large.png"))
    W.render_scene(win.view.map, 0.5).save(png.replace(".png", "-large-map.png"))
    for dark in (False,):
        win._toggle_theme(dark)
        app.processEvents()
        win.grab().save(png.replace(".png", "-light.png"))
    report["problems"] = problems
    print(json.dumps(report, indent=1), flush=True)
    win.close()
    QCoreApplication.processEvents()
    return 0 if ok and not problems and report["large_devices"] == 270 else 1
