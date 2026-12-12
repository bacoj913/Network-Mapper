"""The app's build check (--selftest PICTURE.png): open the window on the demo network (and
its Switches tab), then on a 270-device, 20-switch network (and a 48-port switch), check the
drawing, and save a picture of each. Exits 1 if anything is wrong. Run with
QT_QPA_PLATFORM=offscreen on a machine without a screen."""

import copy
import json
import os
import shutil
import tempfile
import time

from PySide6.QtCore import QCoreApplication, QPoint, QPointF, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QColor, QFontDatabase, QMouseEvent
from PySide6.QtWidgets import QDialog, QLabel

from .. import demo, engine, errorcounts, eventlog, layout, resolve, routes, topology
from .widgets import Blinker
from . import (logpage, mapview, offlinedialogs, resolvewindow, routing, settingsdialog, theme,
               window as W)


def _menu_bar(win):
    """The window's menu bar: on a Mac, the one menu bar every window shares."""
    return getattr(win, "shared_menu_bar", None) or win.menuBar()


def _wait(app, condition, seconds):
    """Let the app run until condition() is true (True) or the time is up (False)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.02)
    return False


def _drawing_problems(win):
    """What is wrong with the map as drawn: layout overlaps, devices missing, bad rows."""
    problems = layout.check(win.view.map.layout)
    rows = win.view.map.rows
    shown = {d["id"] for d in topology.network_model(win.model, win.network_view)["devices"]
             if not win.act_audio.isChecked() or d["kind"] not in layout.HIDDEN_KINDS}
    missing = shown - set(rows) - set(win.view.map.hubs)  # gear is drawn as a node
    if missing:
        problems.append("devices not drawn: %s" % sorted(missing)[:5])
    for item in rows.values():
        if not isinstance(item, mapview.RowItem):
            problems.append("bad row item")
    return problems


def _text_renders(widget):
    """True if the widget's picture has text in it: enough pixels unlike the background in
    the area of the device names (a blank or boxes-only picture fails)."""
    from PySide6.QtGui import QImage
    img = widget.grab().toImage().convertToFormat(QImage.Format_RGB32)
    bg = img.pixelColor(img.width() // 2, img.height() - 30)
    differ = 0
    for y in range(0, img.height(), 3):
        for x in range(0, img.width(), 3):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) \
                    > 90:
                differ += 1
    return differ


def _try_navigation(app, win, report):
    """Find (Ctrl/Cmd+F), zoom around a point, pan: what you'd do to get around the map."""
    from PySide6.QtCore import QPointF
    problems = []
    view = win.view
    win.tabs.setCurrentIndex(0)
    win.find()
    win.search_field.setText("amp main")
    app.processEvents()
    found = [win._device(i)["name"] for i in win.find_matches]
    report["find"] = found
    if found != ["AMP-MAIN-L", "AMP-MAIN-R"] or win.selected != ("device", win.find_matches[0]):
        problems.append("find 'amp main' gave %s" % found)
    win._find_step(1)
    if win.selected != ("device", win.find_matches[1]):
        problems.append("find: Enter did not go to the next match")
    win.search_field.setText("192.168.10.60")  # by IP
    if [win._device(i)["name"] for i in win.find_matches] != ["TALKBACK"]:
        problems.append("find by IP failed")
    # Zoom in around a point: the map under it stays put.
    view.fit()
    app.processEvents()
    pos = QPointF(view.viewport().width() * 0.3, view.viewport().height() * 0.4)
    before = view.mapToScene(pos.toPoint())
    view.zoom_at(2.5, pos)
    after = view.mapToScene(pos.toPoint())
    # In screen pixels (a map unit is smaller than a pixel when zoomed out).
    drift = (abs(before.x() - after.x()) + abs(before.y() - after.y())) * \
        view.transform().m11()
    report["zoom_drift"] = round(drift, 1)
    if drift > 3 or view.auto_fit:
        problems.append("zoom around a point drifted %.1f pixels" % drift)
    # Pan: there is room to once zoomed in, and scrolling moves the map.
    bar = view.verticalScrollBar()
    start = bar.value()
    bar.setValue(start + 100)
    if not view.can_pan() or bar.value() == start:
        problems.append("cannot pan when zoomed in")
    win.search_field.setText("talkback")
    # In the Devices table the same field filters the rows.
    win.tabs.setCurrentIndex(W.PAGES.index("Devices"))
    win.search_field.setText("amp")
    report["filter_devices"] = win.devices_proxy.rowCount()
    if not 0 < win.devices_proxy.rowCount() < win.devices_model.rowCount():
        problems.append("search does not filter Devices (%d rows)" % win.devices_proxy.rowCount())
    win.search_field.clear()
    win.tabs.setCurrentIndex(0)
    return problems


def _try_rename(app, win, report):
    """Your own label for a device: on the map and in the table, kept by MAC, undone."""
    problems = []
    d = next(x for x in win.model["devices"] if x["name"] == "AMP-SUB")
    win.set_label(d, "SUB LEFT")
    renamed = win._device(d["id"])
    rows = win.view.map.rows.get(d["id"])
    in_table = any(win.devices_model.item(r, 0).text() == "SUB LEFT"
                   for r in range(win.devices_model.rowCount()))
    report["rename"] = [renamed["name"], renamed.get("original_name"), in_table]
    if renamed["name"] != "SUB LEFT" or renamed.get("original_name") != "AMP-SUB" or \
            not rows or rows.device["name"] != "SUB LEFT" or not in_table:
        problems.append("rename did not show: %s" % report["rename"])
    win.set_label(renamed, "")  # back to its own name
    if win._device(d["id"])["name"] != "AMP-SUB":
        problems.append("rename could not be undone")
    return problems


def _try_workspaces(app, win, report):
    """Map Only hides the panels: what you select shows in the Details window instead, until a
    click off it. With the pane (Default), selecting shows it and a click off puts it away,
    on every page. A saved workspace comes back as it was."""
    problems = []
    win.use_workspace("Map Only")
    app.processEvents()
    if win.status_dock.isVisible() or win.details_dock.isVisible():
        problems.append("Map Only left a panel showing")
    device = next(d for d in win.model["devices"] if d["name"] == "AMP-SUB")
    win.select("device", device["id"])
    app.processEvents()
    popup = win.details_popup
    report["details_popout"] = bool(popup and popup.isVisible())
    if win.details_dock.isVisible() or not report["details_popout"]:
        problems.append("Map Only: selecting a device did not show its details in a window")
    win.view.backgroundClicked.emit()  # a click off it
    app.processEvents()
    if popup and popup.isVisible():
        problems.append("Map Only: clicking off left the Details window open")
    win.use_workspace("Default")
    win.select("device", device["id"])
    app.processEvents()
    if not win.details_dock.isVisible() or win.details_dock.widget() is not win.details:
        problems.append("Default: Details did not come back to the pane")
    win.view.backgroundClicked.emit()
    app.processEvents()
    if win.details_dock.isVisible() or win.selected:
        problems.append("clicking off the device left Details showing")
    # The same on every page: a click on an empty part of a table, the grid or Connections.
    for page, view in ((1, win.devices_table), (2, win.routing_view)):
        win.tabs.setCurrentIndex(page)
        if view is win.routing_view:
            view.routing.set_all(False)  # devices only: room round the grid to click on
        win.select("device", device["id"])
        app.processEvents()
        hidden = []
        if view is win.devices_table:
            # An empty part of the table: below the last row. On a small screen the rows fill
            # it, so show only the first few while clicking (just before the click: the demo's
            # live updates refill the table).
            for row in range(5, view.model().rowCount()):
                if not view.isRowHidden(row):
                    view.setRowHidden(row, True)
                    hidden.append(row)
        corner = view.viewport().rect().bottomRight() - QPoint(3, 3)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, corner)
        app.processEvents()
        if win.details_dock.isVisible() or win.selected:
            problems.append("clicking off on page %s left Details showing" % W.PAGES[page])
        for row in hidden:
            view.setRowHidden(row, False)
        if view is win.routing_view:
            view.routing.set_all(True)
            # The transmitters' and receivers' names on screen (not moved out of sight by
            # another viewport margin: console.Glass).
            for header in (view.horizontalHeader(), view.verticalHeader()):
                if header.geometry().x() < 0 or header.geometry().y() < 0:
                    problems.append("Flows: the names are out of sight")
    win.tabs.setCurrentIndex(W.PAGES.index("Connections"))
    win.select("device", device["id"])
    win.connections_page.canvas.backgroundClicked.emit()
    app.processEvents()
    if win.details_dock.isVisible():
        problems.append("clicking off on Connections left Details showing")
    win.tabs.setCurrentIndex(0)
    win.select("device", device["id"])
    app.processEvents()
    titles = [a.text().replace("&", "") for a in _menu_bar(win).actions()]
    report["menu_bar"] = titles
    if "Workspace" not in titles or titles.index("Workspace") != titles.index("Map") + 1:
        problems.append("menu bar: no Workspace menu after Map (%s)" % titles)
    saved = dict(win.workspace_now(), page="Switches")  # (its old name: shown as Config)
    win.settings.setValue("workspaces", json.dumps({"Mine": saved}))
    win.use_workspace("Default")
    win.use_workspace("Mine")
    app.processEvents()
    report["workspace"] = [W.PAGES[win.tabs.currentIndex()], win.status_dock.isVisible(),
                           win.details_dock.isVisible()]
    # (Details: on a page other than Network, only if the user added it there)
    if report["workspace"] != ["Config", True, "Config" in win.details_pages]:
        problems.append("saved workspace came back as %s" % report["workspace"])
    # Details on the other pages: closed unless added there (View → Details), page by page.
    toggle = win.details_dock.toggleViewAction()
    win.details_pages = set()
    win.tabs.setCurrentIndex(W.PAGES.index("Devices"))
    win.select("device", device["id"])
    app.processEvents()
    seen = [win.details_dock.isVisible()]
    toggle.trigger()  # added to Devices
    win.tabs.setCurrentIndex(W.PAGES.index("Clock"))
    app.processEvents()
    seen.append(win.details_dock.isVisible())
    win.tabs.setCurrentIndex(W.PAGES.index("Devices"))
    app.processEvents()
    seen.append(win.details_dock.isVisible())
    toggle.trigger()  # removed again
    win.tabs.setCurrentIndex(0)
    app.processEvents()
    seen.append(win.details_dock.isVisible())
    report["details_by_page"] = seen
    if seen != [False, False, True, True] or win.details_pages:
        problems.append("Details on other pages: %s %s" % (seen, win.details_pages))
    # An amplifier in standby: grayed out in the Devices table (and on the map and sidebar).
    standby = [d for d in win.model["devices"] if topology.in_standby(d)]
    report["standby"] = [d["name"] for d in standby]
    for d in standby:
        cells = win.devices_model.findItems(d["name"])
        if cells and cells[0].foreground().color() != win.colors["faint"]:
            problems.append("%s is in standby but not grayed out" % d["name"])
    # Show IP Addresses (the map's button): every device by its address, then by name again.
    win.act_addresses.setChecked(True)
    app.processEvents()
    rows = list(win.view.map.rows.values())
    shown = [r.shown_name() for r in rows if r.device.get("ips")]
    report["show_addresses"] = shown[:3]
    if not shown or any(n not in r.device["ips"] for n, r in
                        zip(shown, [r for r in rows if r.device.get("ips")])):
        problems.append("Show IP Addresses: rows show %s" % shown[:5])
    win.act_addresses.setChecked(False)
    app.processEvents()
    if any(r.shown_name() != r.device["name"] for r in win.view.map.rows.values()):
        problems.append("Show IP Addresses off: rows still show addresses")
    # A router on a switch port: its VLAN on its card, as a device row has.
    router = next((h for h in win.view.map.hubs.values()
                   if (h.hub.data.get("role") or "") == "Router" and h.hub.attached), None)
    report["router_vlan"] = [t[0] for t in router.tags] if router else None
    if router is not None:  # (the demo's VLAN 99 has no color: no tag, as on a row)
        vlan = next(a.get("vlan") for a in router.hub.gear["attachments"] if a.get("vlan"))
        colored = bool(((win.model.get("vlan_info") or {}).get(str(vlan)) or {}).get("color"))
        if [t[0] for t in router.tags if t[0] != "CTL"] != ([str(vlan)] if colored else []) or \
                (router.tags and router.tags[-1][0] == "CTL" and len(router.tags) > 1):
            problems.append("%s: its card's tags are %s (VLAN %s)"
                            % (router.title, report["router_vlan"], vlan))
    # Turn On, read back: the amplifier is shown on at once (no rescan of the network).
    for d in standby[:1]:
        win.amp_power_read(d["id"], False)
        again = next(x for x in win.model["devices"] if x["id"] == d["id"])
        report["power_read_back"] = [d["name"], again["unica"].get("standby")]
        if topology.in_standby(again):
            problems.append("%s: turned on, but still shown in standby" % d["name"])
        win.amp_power_read(d["id"], True)  # (back as the demo has it)
    win.use_workspace("Default")
    app.processEvents()
    return problems


def _try_beta_off_sends_nothing(app, win, report):
    """With Beta off, a scan asks for nothing Beta does on the network: no cable tests (they
    write to the switches), no link delays from Milan devices. With it on, they are allowed."""
    problems = []
    sent = []
    scan, beta = win.engine.scan, win.prefs.get("beta")
    win.engine.scan = sent.append  # (the options the scan would get; no scan is run)
    try:
        for on in (False, True):
            win.prefs["beta"] = on
            win.options["cable_test"] = "unused"
            win.rescan()
            options = sent[-1]
            report.setdefault("beta_scan_options", []).append(
                [on, options.get("cable_test"), options.get("link_delay")])
            if not on and (options.get("cable_test") != "off" or options.get("link_delay")):
                problems.append("Beta off, but the scan would still ask for: %s" % options)
            if on and not options.get("link_delay"):
                problems.append("Beta on, but no link delays asked for")
    finally:
        win.engine.scan, win.prefs["beta"] = scan, beta
        win.options["cable_test"] = "off"
    return problems


def _try_drag_switch(app, win, report):
    """Dragging a switch by its title bar moves it and everything under it (its devices, and
    the switches below it); the link up to it bends to follow; it stays after a redraw; Reset
    Switch Positions puts it back."""
    problems = []
    win.tabs.setCurrentIndex(0)
    app.processEvents()
    view, scene = win.view, win.view.map
    # (a switch under its parent, reached by a drop from its rail: not one beside it)
    hub = next(h for h in scene.layout.hubs if h.parent is not None and h.devices and
               h not in h.parent.left + h.parent.right)
    item = scene.hubs[hub.id]
    before = item.rect.topLeft()
    rows_before = {d["id"]: scene.rows[d["id"]].rect.topLeft() for d, _ in hub.devices}
    start = view.mapFromScene(QPointF(item.rect.x() + 40, item.rect.y() + 8))
    end = start + QPoint(120, 90)

    def send(kind, at, button, buttons):
        """A mouse event on the map, as a person's hand would give it."""
        handler = {QMouseEvent.MouseButtonPress: view.mousePressEvent,
                   QMouseEvent.MouseMove: view.mouseMoveEvent,
                   QMouseEvent.MouseButtonRelease: view.mouseReleaseEvent}[kind]
        handler(QMouseEvent(kind, QPointF(at), QPointF(view.viewport().mapToGlobal(at)),
                            button, buttons, Qt.NoModifier))
    up = next((item for line, item in scene.line_items if line.get("child") == hub.id), None)
    still = up.path().boundingRect() if up is not None else None
    send(QMouseEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton)
    send(QMouseEvent.MouseMove, start + QPoint(60, 45), Qt.NoButton, Qt.LeftButton)
    # Mid-drag, before the drop: the link up to it already follows (not left behind), by the
    # next frame (a drag is drawn once a frame).
    if up is None or not _wait(app, lambda: up.path().boundingRect() != still, 1.0):
        problems.append("Dragging %s: its link does not follow during the drag"
                        % hub.data["name"])
    send(QMouseEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
    send(QMouseEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    app.processEvents()
    moved = win.moved()
    report["cursor_after_drag"] = str(view.viewport().cursor().shape())
    if view.viewport().cursor().shape() != Qt.ArrowCursor:
        problems.append("After dragging %s, the map's cursor is %s, not the arrow"
                        % (hub.data["name"], view.viewport().cursor().shape()))
    item = scene.hubs.get(hub.id)
    shift = (view.mapToScene(end) - view.mapToScene(start))
    report["drag_switch"] = [hub.data["name"], moved.get(hub.id)]
    if hub.id not in moved or item is None or \
            abs(item.rect.x() - before.x() - shift.x()) > 2 or \
            abs(item.rect.y() - before.y() - shift.y()) > 2:
        problems.append("Dragging %s: not moved (%s)" % (hub.data["name"], moved))
    elif any(abs(scene.rows[i].rect.x() - p.x() - shift.x()) > 2 for i, p in rows_before.items()
             if i in scene.rows):
        problems.append("Dragging %s: its devices stayed behind" % hub.data["name"])
    # Dropped below its parent's rail: the link drops straight down from that rail, which now
    # reaches across to it (no detour back to where the switch was).
    link = next((ln for ln in scene.layout.lines if ln.get("child") == hub.id), None)
    item = scene.hubs.get(hub.id)
    if link is None or item is None or len(link["points"]) != 2 or \
            abs(link["points"][-1][0] - link["points"][0][0]) > 0.5 or \
            not item.rect.x() <= link["points"][0][0] <= item.rect.right():
        problems.append("Dragging %s: the link up to it is %s"
                        % (hub.data["name"], link and link["points"]))
    rail_y = link["points"][0][1] if link else None
    if link and not any(ln["kind"] == "rail" and ln["points"][0][1] == rail_y and
                        min(p[0] for p in ln["points"]) <= link["points"][0][0] <=
                        max(p[0] for p in ln["points"]) for ln in scene.layout.lines):
        problems.append("Dragging %s: its parent's rail does not reach it" % hub.data["name"])
    if not win.act_reset_moved.isEnabled():
        problems.append("Reset Switch Positions: not available after a drag")
    win.act_reset_moved.trigger()  # as from the menu (which passes its checked state)
    app.processEvents()
    item = scene.hubs.get(hub.id)
    if win.moved() or item is None or abs(item.rect.x() - before.x()) > 2:
        problems.append("Reset Switch Positions: %s not back" % hub.data["name"])
    return problems


def _try_flows_empty(app, win, report):
    """Flows with no devices: Dante and Milan / AVB can still be picked, each with its own
    empty page."""
    problems = []
    page = win.tabs.widget(W.PAGES.index("Flows"))
    saved = win.raw_model
    model = copy.deepcopy(saved)
    model.update(devices=[], flows=[], issues=[])
    win.set_model(model)
    win.tabs.setCurrentIndex(W.PAGES.index("Flows"))
    app.processEvents()
    shown = []
    for index in (1, 0):
        page.domain.buttons[index].click()
        app.processEvents()
        shown.append((page.view.routing.domain, page.empty.title.text(),
                      page.stack.currentWidget() is page.empty))
    report["flows_empty"] = shown
    if shown != [("avb", "No Milan or AVB devices", True), ("dante", "No Dante devices", True)]:
        problems.append("Flows with no devices: %s" % shown)
    page.chosen = False  # back to showing whichever has devices
    win.set_model(saved)
    app.processEvents()
    return problems


def _try_routing(app, win, report, png):
    """The Flows page: a routing grid; opening a device shows its channels."""
    problems = []
    grid = win.routing_view.routing
    win.tabs.setCurrentIndex(W.PAGES.index("Flows"))
    app.processEvents()
    rows = {grid.names[d]: i for i, (d, ch) in enumerate(grid.rows) if ch is None}
    cols = {grid.names[d]: i for i, (d, ch) in enumerate(grid.cols) if ch is None}
    report["routing"] = [len(grid.rows), len(grid.cols)]
    count, worst, _ = grid.cell(rows["FOH-CONSOLE"], cols["STAGEBOX-1"])
    if count != 16 or worst != "ok":
        problems.append("routing grid: FOH-CONSOLE from STAGEBOX-1 shows %s %s" % (count, worst))
    if grid.data(grid.index(rows["FOH-CONSOLE"], cols["STAGEBOX-1"]), Qt.DisplayRole):
        problems.append("routing grid: a crosspoint shows text (a count) instead of a mark")
    opened = [ch for d, ch in grid.rows if grid.names[d] == "AMP-FILL" and ch]
    if not opened:
        problems.append("routing grid: AMP-FILL is not open into its channels")
    else:
        row = next(i for i, (d, ch) in enumerate(grid.rows)
                   if grid.names[d] == "AMP-FILL" and ch == "In 1")
        col = next(i for i, (d, ch) in enumerate(grid.cols)
                   if grid.names[d] == "FOH-CONSOLE" and ch)
        marks = [grid.data(grid.index(row, c), routing.MARK_ROLE)
                 for c in range(len(grid.cols)) if grid.cols[c][0] == grid.cols[col][0]]
        if ("error", False) not in marks:
            problems.append("routing grid: AMP-FILL In 1 is not shown failing")
    grid.toggle(Qt.Vertical, rows["AMP-FILL"])
    if [ch for d, ch in grid.rows if grid.names[d] == "AMP-FILL" and ch]:
        problems.append("routing grid: AMP-FILL did not close to one row")
    grid.set_all(True)
    problems += _try_route_click(app, win, report)
    problems += _try_route_many(win, report)
    win.grab().save(png.replace(".png", "-flows.png"))
    win.tabs.setCurrentIndex(0)
    return problems


def _try_route_many(win, report):
    """Ctrl-click (⌘-click) in the routing grid, as in Dante Controller: a diagonal from a
    crosspoint; 1 to 1 where two devices meet; clearing where they already have
    subscriptions."""
    problems = []
    ids = {d["name"]: d["id"] for d in win.model["devices"]}
    sent = []
    batch, win.route_batch = win.route_batch, sent.append
    try:
        win._route_many(ids["AMP-MAIN-L"], "In 3", ids["FOH-CONSOLE"], "03")
        win._route_many(ids["DS10-DELAYS"], None, ids["STAGEBOX-1"], None)
        win._route_many(ids["AMP-MAIN-L"], None, ids["FOH-CONSOLE"], None)
    finally:
        win.route_batch = batch
    got = [[(r, t, on) for _, r, _, t, on in todo] for todo in sent]
    report["route_many"] = got
    want = [[("In 3", "03", True), ("In 4", "04", True)],
            [("In 1", "01", True), ("In 2", "02", True)],
            [("In 1", "L", False), ("In 2", "L", False)]]
    if got != want:
        problems.append("Ctrl-click routing: %s, not %s" % (got, want))
    return problems


def _try_log(app, win, report, png):
    """The Log page: the first scan's problems, then what a changed scan adds, each
    severity in its own color."""
    problems = []
    page = win.log_page
    if win.log_last is None:  # the demo came from a file, not a scan: log it as one
        win.log_scan(win.raw_model)
    first = len(page.entries)
    if not any(e["text"].startswith("Scanned: ") for e in page.entries):
        problems.append("log: no entry for the first scan")
    if not any(e["text"].startswith("Found (Amplifier") for e in page.entries):
        problems.append("log: the first scan did not list the devices it found")
    later = copy.deepcopy(win.raw_model)
    later["generated"] = (later.get("generated") or 0) + 60
    gone = next(d for d in later["devices"] if d["name"] == "RECORD-PC")
    later["devices"].remove(gone)
    stage = next(s for s in later["switches"] if s["name"] == "SW-STAGE")
    port = next(p for p in stage["ports"].values() if p.get("in_errors"))
    port["in_errors"] += 25
    milan = next(d for d in later["devices"] if d["name"] == "MILAN-AMP-1")
    milan["avb"]["counters"]["streams_in"]["0"]["media_unlocked"] += 1
    fixed = next(i for i in later["issues"] if i["severity"] == "error")
    later["issues"].remove(fixed)
    win.log_scan(later)
    texts = [e["text"] for e in page.entries[first:]]
    report["log"] = [first, len(page.entries)]
    for want in ("Went offline", "25 new input errors", "Cleared: ",
                 "Stream in 0: lost media lock once"):
        if not any(want in t for t in texts):
            problems.append("log: nothing says %r after a changed scan (%s)" % (want, texts))
    gone = [d["name"] for d in win.raw_model["devices"]
            if d["id"] not in {x["id"] for x in later["devices"]} and d["kind"] != "self"]
    win._fill_issues()
    errors = win.sidebar.problem_texts()
    for name in gone:  # still in Errors, though they are no longer on the map
        if not any(name in t and "went offline" in t for t in errors):
            problems.append("Errors: %s went offline but is not listed (%s)" % (name, errors))
    win.dismiss_offline()
    if any("went offline" in t for t in win.sidebar.problem_texts()):
        problems.append("Errors: Clear All Offline Devices leaves them listed")
    win.log_last = win.raw_model  # back to the map on screen
    amp = next(d for d in win.model["devices"] if d["name"] == "MILAN-AMP-1")
    html = win._device_html(amp)
    if "Errors Since Start" not in html or "14 packets lost" not in html:
        problems.append("Details: MILAN-AMP-1's error counters are not shown")
    win.tabs.setCurrentWidget(page)
    app.processEvents()
    model = page.model
    for row in range(model.rowCount()):  # errors and warnings: the whole line in color
        severity = model.index(row, 0).data(logpage.SEVERITY_ROLE)
        brushes = [model.index(row, c).data(Qt.ForegroundRole) for c in range(4)]
        if severity in ("error", "warning"):
            if any(b is None or b.color() != QColor(theme.STATUS[severity]) for b in brushes):
                problems.append("log: a %s line is not all in its color" % severity)
                break
        elif any(b is not None for b in brushes):
            problems.append("log: a %s line is colored" % severity)
            break
    page.show_box.setCurrentIndex(2)  # errors only
    shown = {page.proxy.index(r, 0).data(logpage.SEVERITY_ROLE)
             for r in range(page.proxy.rowCount())}
    if shown - {"error"}:
        problems.append("log: Errors Only shows %s" % sorted(shown))
    page.show_box.setCurrentIndex(0)
    win.grab().save(png.replace(".png", "-log.png"))
    win.tabs.setCurrentIndex(0)
    return problems


def _try_gear_colors(win, report):
    """Routers, switches and access points each in their own color on the map."""
    kinds = {}
    for item in win.view.map.items():
        if isinstance(item, mapview.HubItem):
            kinds[item.hub.data["name"]] = item._gear_color()
    report["gear_colors"] = {k: kinds.get(k) for k in (
        "venue-gateway.venue.lan", "SW-FOH", "u6-lite-foh.venue.lan")}
    if list(report["gear_colors"].values()) != ["router", "switch", "access_point"]:
        return ["map: router / switch / access point colors are %s" % report["gear_colors"]]
    return []


def _try_sidebar(app, win, report):
    """The sidebar: its sections, a device in it goes to the map, a group shows only its
    devices on every page, and it hides with View → Sidebar."""
    problems = []
    bar = win.sidebar
    titles = [bar.topLevelItem(i).text(0).split("  ")[0] for i in range(bar.topLevelItemCount())]
    if titles != ["ERRORS", "GROUPS", "DEVICES", "SWITCHES AND ROUTERS"]:
        problems.append("sidebar sections: %s" % titles)
    devices = bar.sections["devices"]
    items = [devices.child(i).child(j) for i in range(devices.childCount())
             for j in range(devices.child(i).childCount())]
    amp = next((i for i in items if i.text(0) == "AMP-MAIN-L"), None)
    if amp is None:
        problems.append("sidebar: AMP-MAIN-L is not under Devices")
    else:
        bar.itemClicked.emit(amp, 0)
        app.processEvents()
        if not win.selected or win._device(win.selected[1])["name"] != "AMP-MAIN-L":
            problems.append("sidebar: clicking AMP-MAIN-L did not select it")
    # A group of two amplifiers: every page shows only them (and the network's own gear).
    ids = [d["id"] for d in win.model["devices"] if d["name"] in ("AMP-MAIN-L", "AMP-MAIN-R")]
    win._save_groups({"Mains": sorted(win.label_key(d) for d in win.model["devices"]
                                      if d["id"] in ids)})
    win._fill_issues()
    group = next((bar.sections["groups"].child(i) for i in range(
        bar.sections["groups"].childCount()) if bar.sections["groups"].child(i).text(0)
        .startswith("Mains")), None)
    if group is None:
        problems.append("sidebar: the new group is not listed")
    else:
        bar.itemClicked.emit(group, 0)
        app.processEvents()
        shown = sorted(win.devices_proxy.index(r, 0).data()
                       for r in range(win.devices_proxy.rowCount()))
        report["group_devices"] = shown
        if shown != ["AMP-MAIN-L", "AMP-MAIN-R"]:
            problems.append("group Mains: the Devices page shows %s" % shown)
        rows = {win.routing_view.routing.names.get(d) for d, _ in win.routing_view.routing.rows}
        if rows - {"AMP-MAIN-L", "AMP-MAIN-R"}:
            problems.append("group Mains: Flows shows %s" % sorted(rows))
        all_item = bar.sections["groups"].child(0)
        bar.itemClicked.emit(all_item, 0)
        app.processEvents()
        if win.group is not None or win.devices_proxy.rowCount() < 10:
            problems.append("All Devices did not bring every device back")
    win._save_groups({})
    win._fill_issues()
    win.act_sidebar.trigger()
    app.processEvents()
    hidden = not win.status_dock.isVisible()
    win.act_sidebar.trigger()
    app.processEvents()
    report["sidebar_toggle"] = [hidden, win.status_dock.isVisible()]
    if report["sidebar_toggle"] != [True, True]:
        problems.append("View → Sidebar: %s" % report["sidebar_toggle"])
    return problems


def _try_pa_view(app, win, report):
    """Map → PA View: the map laid out from FOH, each switch with its cable tape; off
    again, the ordinary map."""
    win.act_pa.setChecked(True)
    win._redraw()
    app.processEvents()
    hubs = win.view.map.hubs
    tapes = {h.title: (h.pa or {}).get("text") for h in hubs.values()}
    lay = win.view.map.layout
    top = min(lay.hubs, key=lambda h: h.rect.y).data["name"]
    report["pa_view"] = {"top": top, "tapes": tapes}
    problems = []
    if not any(tapes.values()):
        problems.append("PA View: no switch has its color code: %s" % tapes)
    if top != "SW-FOH":
        problems.append("PA View: %s at the top, not the FOH switch" % top)
    from .. import layout as L
    problems += ["PA View: %s" % p for p in L.check(lay)]
    # Every corner rounded alike (Settings → Map → Rounded line corners is on by default).
    square = L.square_corners(L.join_corners(lay.lines, win.view.map.corner_radius or 8))
    if square:
        problems.append("PA View: square corners at %s" % square[:3])
    win.act_pa.setChecked(False)
    win._redraw()
    app.processEvents()
    if any(h.pa for h in win.view.map.hubs.values()):
        problems.append("PA View off: switches still drawn with the color code")
    return problems


def _try_zoom_buttons(app, win, report):
    """The map's zoom buttons are icons (−, +, fit), and fit fits the map."""
    buttons = win.view.zoom_buttons
    report["zoom_buttons"] = {k: (b.text(), not b.icon().isNull()) for k, b in buttons.items()}
    problems = ["zoom button %s is not an icon" % k for k, b in buttons.items()
                if b.text() or b.icon().isNull()]
    # Vector icons keep their shape in a wider space (a button's whole width): never stretched.
    from PySide6.QtCore import QSize
    for name, button in buttons.items():
        drawn = button.icon().actualSize(QSize(40, 18))
        if drawn.width() != drawn.height():
            problems.append("Zoom button %s: icon drawn %dx%d, stretched"
                            % (name, drawn.width(), drawn.height()))
    win.view.zoom(2.0)
    app.processEvents()
    buttons["fit"].click()
    app.processEvents()
    if not win.view.auto_fit:
        problems.append("the fit button did not fit the map")
    return problems


def _try_network_switch_without_secondary(app, win, report):
    """No secondary network: the switch still shows, Secondary and Both grayed out, and the
    map on the primary even if Secondary was picked before."""
    problems = []
    model = topology.build(demo.raw())
    model["switches"] = [s for s in model["switches"] if s.get("network") != "secondary"]
    for d in model["devices"]:
        d["networks"] = ["primary"]
        d["attachments"] = [a for a in d["attachments"] if a.get("network") != "secondary"]
    saved = win.raw_model
    win.network_view = "secondary"
    win.set_model(model)
    app.processEvents()
    buttons = win.net_buttons
    report["network_switch_alone"] = [win.net_switch.isVisible(),
                                      [k for k, b in buttons.items() if b.isEnabled()],
                                      [k for k, b in buttons.items() if b.isChecked()]]
    # (Always chosen: Secondary without a secondary network is an empty map with a note.)
    alone = [True, ["primary", "secondary", "both"], ["secondary"]]
    if report["network_switch_alone"] != alone:
        problems.append("network switch without a secondary network: %s"
                        % report["network_switch_alone"])
    note = getattr(win, "secondary_note", None)
    if win.view.map.rows or note is None or not note.isVisible():
        problems.append("Secondary picked with no secondary network: not an empty map with "
                        "its note")
    win.show_network("primary")
    app.processEvents()
    if not win.view.map.rows or note.isVisible():
        problems.append("Primary after Secondary: map empty or the note still shown")
    win.network_view = "primary"
    win.set_model(saved)
    app.processEvents()
    return problems


def _try_clock(app, win, report, png):
    """The Clock page: a card for the Dante PTP domain and the gPTP one, the leader starred,
    TALKBACK's odd sample rate flagged."""
    problems = []
    page = win.clock_page
    win.tabs.setCurrentWidget(page)
    app.processEvents()
    titles = [page.cards.itemAt(i).widget().findChildren(QLabel)[0].text()
              for i in range(page.cards.count()) if page.cards.itemAt(i).widget()]
    report["clock_cards"] = titles
    if not any(t.startswith("DANTE") for t in titles) or not any("GPTP" in t for t in titles):
        problems.append("Clock: cards %s" % titles)
    model = page.table_model
    rows = {model.item(r, 0).text(): r for r in range(model.rowCount())}
    if model.item(rows.get("FOH-CONSOLE", 0), 2).text() != "★ Leader":
        problems.append("Clock: FOH-CONSOLE is not shown as the leader")
    talkback = rows.get("TALKBACK")
    if talkback is None or model.item(talkback, 5).foreground().color() != \
            QColor(theme.STATUS["warning"]):
        problems.append("Clock: TALKBACK's 44.1 kHz is not flagged")
    win.grab().save(png.replace(".png", "-clock.png"))
    win.tabs.setCurrentIndex(0)
    return problems


def _try_readable(app, win, report, png):
    """Every color reads on its background, in both themes and in color-blind mode; color-
    blind mode (Settings) swaps the colors and marks errors and warnings by shape too."""
    problems = []
    for dark in (True, False):
        base = theme.DARK if dark else theme.LIGHT
        for colorblind in (False, True):
            for key, value in theme.fitted(dark, colorblind).items():
                if key in theme.KEEP and not colorblind:
                    continue  # the error and warning colors stay as they are
                worst = min(theme.contrast(value, base[b]) for b in (
                    "base", "window", "panel", "node_head", "node_body", "row_hover"))
                if worst < 4.5:
                    problems.append("%s %s%s is hard to read (%.1f:1)" % (
                        "dark" if dark else "light", key, " (color-blind)" if colorblind
                        else "", worst))
        for fg in ("text", "muted"):
            if theme.contrast(base[fg], base["node_head"]) < 4.5:
                problems.append("a map card's %s is hard to read on its header" % fg)
    for on in (False, True):  # Vibrant Colors: full-color bars, or a quieter tint
        win.act_vibrant.setChecked(on)
        app.processEvents()
        fill, ink = theme.bar_colors("switch", win.colors)
        vivid = fill.hslSaturationF() > 0.6
        if vivid != on or theme.contrast(fill, ink) < 4.5:
            problems.append("Vibrant Colors %s: switch bar %s, text %s" % (
                "on" if on else "off", fill.name(), ink.name()))
    dialog = W.SettingsDialog(dict(win.options, **win.prefs_now()), win, "Appearance",
                              list(W.WORKSPACES))
    if not all(hasattr(dialog, k) for k in ("dark", "vibrant", "colorblind")):
        problems.append("Settings has no Display toggles")
    tabs = dialog.page_names()
    spaces = [dialog.workspace.itemText(i) for i in range(dialog.workspace.count())]
    report["settings_tabs"] = [tabs, spaces]
    if tabs != list(settingsdialog.PAGES) or not {"Default", "Map Only"} <= set(spaces):
        problems.append("Settings: pages %s, workspaces %s" % (tabs, spaces))
    dialog.workspace.setCurrentIndex(dialog.workspace.findData("Map Only"))
    if dialog.workspace_chosen() != "Map Only" or dialog.delete_workspace.isEnabled():
        problems.append("Settings: picking Map Only does not take (or it could be deleted)")
    dialog.deleteLater()
    normal_error = theme.STATUS["error"]
    win.set_colorblind(True)
    app.processEvents()
    report["colorblind_status"] = dict(theme.STATUS)
    if theme.STATUS["error"] == normal_error or win.colors["error"].name() != theme.STATUS[
            "error"]:
        problems.append("color-blind mode does not change the error color")
    if (theme.shape(theme.STATUS["error"]), theme.shape(theme.STATUS["warning"])) != (
            "square", "triangle"):
        problems.append("color-blind mode does not mark errors and warnings by shape")
    win.grab().save(png.replace(".png", "-colorblind.png"))
    win.set_colorblind(False)
    app.processEvents()
    if theme.STATUS["error"] != normal_error or theme.shape(normal_error) != "circle":
        problems.append("turning color-blind mode off does not bring the colors back")
    return problems


def _try_live_events(app, win, report):
    """Events heard between scans: into the Log at once, and a device that goes offline shows
    so (Errors, map, Devices) until it is heard again, with no scan."""
    problems = []
    amp = next(d for d in win.model["devices"] if d["name"] == "AMP-MAIN-L")
    seq = win.event_seq
    before = len(win.log_page.entries)
    win.take_events([
        {"seq": seq + 1, "time": time.time(), "severity": "warning", "source": "Clock",
         "text": "Clock leader changed: FOH-CONSOLE → STAGEBOX-1 (PTPv1 _DFLT)", "device": None,
         "switch": None},
        {"seq": seq + 2, "time": time.time(), "severity": "error", "source": "AMP-MAIN-L",
         "text": "Went offline (no Dante heartbeat for 6 s)", "device": amp["id"],
         "switch": None, "state": "offline"}])
    app.processEvents()
    texts = [e["text"] for e in win.log_page.entries[before:]]
    if len(texts) != 2 or "seq" in win.log_page.entries[-1]:
        problems.append("live events in the Log: %s" % texts)
    if not any("AMP-MAIN-L: Went offline" in t for t in win.sidebar.problem_texts()):
        problems.append("live offline is not in Errors: %s" % win.sidebar.problem_texts()[:3])
    if win._severity().get(amp["id"]) != "error":
        problems.append("live offline: AMP-MAIN-L's light is not red")
    win.take_events([{"seq": seq + 2, "time": time.time(), "severity": "error",
                      "source": "AMP-MAIN-L", "text": "again", "device": amp["id"],
                      "switch": None, "state": "offline"}])  # the same event: taken once
    if len(win.log_page.entries) != before + 2:
        problems.append("an event was taken twice")
    win.take_events([{"seq": seq + 3, "time": time.time(), "severity": "ok",
                      "source": "AMP-MAIN-L", "text": "Back online (Dante heartbeat at "
                      "192.168.10.31)", "device": amp["id"], "switch": None,
                      "state": "online"}])
    if any("AMP-MAIN-L: Went offline" in t for t in win.sidebar.problem_texts()) or \
            win._severity().get(amp["id"]):
        problems.append("back online: AMP-MAIN-L still shows offline")
    report["live_events"] = texts
    return problems


def _try_overlays(app, win, report, png):
    """Map Overlays: traffic on rows and switch links (the demo's, from its routing), cable
    lengths (Beta), link load colors; each its own toggle."""
    problems = []
    win.tabs.setCurrentIndex(0)
    _wait(app, lambda: bool(win.rates), 5)
    rows = win.view.map.rows
    ids = {d["name"]: d["id"] for d in win.model["devices"]}
    foh = rows.get(ids["FOH-CONSOLE"])
    stagebox = rows.get(ids["STAGEBOX-1"])
    fill = rows.get(ids["AMP-FILL"])
    report["overlays"] = [foh and foh.traffic, stagebox and stagebox.cable, fill and fill.cable]
    if not foh or not foh.traffic or foh.traffic[0] < 50e6:
        problems.append("Traffic: FOH-CONSOLE's is not shown (%s)" % (foh and foh.traffic,))
    if not stagebox or stagebox.cable != ("4 m", False) or not fill or \
            fill.cable != ("short at 23 m", True):
        problems.append("Cable lengths: %s, %s" % (stagebox and stagebox.cable,
                                                   fill and fill.cable))
    labels = [item["label"].text() for item in win.view.map.links.values() if item["label"]]
    if not any("↓" in t for t in labels):
        problems.append("Traffic is not on the switch links: %s" % labels)
    for act in (win.act_traffic, win.act_cable):  # each off on its own
        act.setChecked(False)
    app.processEvents()
    if foh.traffic or stagebox.cable:
        problems.append("Map Overlays: turned off, still shown")
    for act in (win.act_traffic, win.act_cable):
        act.setChecked(True)
    # Switch Ports: off until turned on (the port is on hover either way).
    if any(r.show_port for r in rows.values()):
        problems.append("Switch Ports: shown while off")
    win.act_ports.setChecked(True)
    app.processEvents()
    if not all(r.show_port for r in rows.values()) or "Port 1" not in stagebox.toolTip():
        problems.append("Switch Ports: not shown when turned on")
    win.act_ports.setChecked(False)
    # Ping Times: off until turned on; the demo's made-up replies, AMP-FILL dropping some.
    if foh.ping:
        problems.append("Ping Times: shown while off")
    win.act_ping.setChecked(True)
    app.processEvents()
    report["pings"] = [foh.ping, fill.ping]
    if not foh.ping or foh.ping[1] or not fill.ping or "lost" not in fill.ping[0]:
        problems.append("Ping Times: FOH-CONSOLE %s, AMP-FILL %s" % (foh.ping, fill.ping))
    win.grab().save(png.replace(".png", "-pings.png"))
    win.act_ping.setChecked(False)
    app.processEvents()
    foh = win.view.map.rows.get(ids["FOH-CONSOLE"])  # the map was redrawn: its row now
    if foh.ping:
        problems.append("Ping Times: still shown after turning it off")
    # A link nearly full turns red.
    win.take_rates({sw["ip"]: {"9": [9.5e8, 9.5e8]} for sw in win.model["switches"]
                    if sw["name"] == "SW-FOH"})
    stage = next(s["id"] for s in win.model["switches"] if s["name"] == "SW-STAGE")
    link = win.view.map.links.get(stage)
    color = link and link["paths"][0].pen().color()
    if not link or color != win.colors["error"]:
        problems.append("Link Load Colors: a 95%% full link is %s" % (color and color.name()))
    win.grab().save(png.replace(".png", "-overlays.png"))
    problems += _try_card_width(app, win, report, png)
    win.rates = {}
    return problems


def _try_card_width(app, win, report, png):
    """Settings > Map > Card width: Standard shortens long names and keeps every extra;
    Fit Contents makes each card as wide as its own fullest row."""
    from .. import layout as L
    problems = []
    tags = {t for row in win.view.map.rows.values() for t, *_ in row.tags()}
    if not {"D", "M"} <= tags:
        problems.append("Map tags: %s (no Dante or Milan tag)" % sorted(tags))
    win.apply_prefs({"card_width": "fit"})
    app.processEvents()
    need = win.view.map.needed_widths()
    cards = {h.id: h.rect.w for h in win.view.map.layout.hubs}
    report["card_width_fit"] = sorted({round(w) for w in cards.values()})
    for hub_id, w in cards.items():
        if w < min(need.get(hub_id, 0), L.FIT_MAX) - 1:
            problems.append("Card width Fit: card %d wide, its fullest row needs %d"
                            % (w, need[hub_id]))
        elif w > max(need.get(hub_id, 0), L.CARD_WIDTHS["standard"]) + 1:
            problems.append("Card width Fit: card %d wide, its fullest row needs only %d"
                            % (w, need.get(hub_id, 0)))
    win.grab().save(png.replace(".png", "-fit.png"))
    win.apply_prefs({"card_width": "standard"})
    app.processEvents()
    if L.NODE_W != 230 or L.FIT_W:
        problems.append("Card width Standard: %d" % L.NODE_W)
    return problems


def _try_report(app, win, report):
    """File → Export → Network Report: a PDF of a few landscape A4 pages, with the map."""
    problems = []
    folder = tempfile.mkdtemp()
    path = win.write_report(os.path.join(folder, "report"))
    if not path or not os.path.exists(path):
        return ["Network Report: no PDF written"]
    with open(path, "rb") as f:
        data = f.read()
    pages = data.count(b"/Type /Page\n") + data.count(b"/Type /Page ") + \
        data.count(b"/Type/Page") - data.count(b"/Type/Pages")
    report["network_report"] = [os.path.basename(path), len(data), pages]
    if not data.startswith(b"%PDF") or len(data) < 20000 or b"/Image" not in data:
        problems.append("Network Report: %d bytes, %s" % (len(data), data[:8]))
    shutil.copy(path, os.path.join(os.path.dirname(win.selftest_png), "network-report.pdf")) \
        if getattr(win, "selftest_png", None) else None
    return problems


def _try_bug_report(app, win, report):
    """Help → Report a Bug…: the report file holds its parts, and no password or community
    from Settings."""
    import zipfile
    problems = []
    if win.act_report.text() != "Report a Bug…":
        problems.append("Help menu: %s, not Report a Bug…" % win.act_report.text())
    win.settings.setValue("pref_read_community", "selftest-secret")
    path = os.path.join(tempfile.mkdtemp(), "bug.zip")
    names = win.write_bug_report(path, "Self-test description", include_map=True)
    with zipfile.ZipFile(path) as z:
        everything = b"".join(z.read(n) for n in z.namelist())
        text = z.read("report.txt").decode()
    win.settings.remove("pref_read_community")
    report["bug_report"] = names
    if "report.txt" not in names or "map.json" not in names:
        problems.append("bug report: %s" % names)
    if b"selftest-secret" in everything:
        problems.append("bug report: a community from Settings is in it")
    for part in ("Self-test description", "Errors", "Scan Log", "Network Cards"):
        if part not in text:
            problems.append("bug report: no %s" % part)
    if "map.json" in win.write_bug_report(path):
        problems.append("bug report: the map is in it without being asked for")
    return problems


def _try_remembered_name(app, win, report):
    """A device found later without a name (only in a switch's MAC table) keeps the name it
    had in an earlier scan (Settings → Errors & Log → Unnamed Devices on); off, it does not."""
    problems = []
    named = next((d for d in win.raw_model["devices"] if d["kind"] == "other" and d["macs"]
                  and not topology.unresolved(d)), None)
    if not named:
        return ["remembered name: no named device in the demo"]
    win._remembered(win.raw_model)  # (an earlier scan: its name is remembered)
    later = copy.deepcopy(win.raw_model)
    for d in later["devices"]:
        if d["id"] == named["id"]:
            d.update(name="%s device" % (d.get("manufacturer") or "Microchip Technology"),
                     manufacturer=d.get("manufacturer") or "Microchip Technology", ips=[])
    off = next(d for d in win._remembered(later)["devices"] if d["id"] == named["id"])
    if off.get("remembered_name"):
        problems.append("remembered name: used with Unnamed Devices off")
    was = win.prefs.get("earlier_names")
    win.prefs["earlier_names"] = True
    again = next(d for d in win._remembered(later)["devices"] if d["id"] == named["id"])
    win.prefs["earlier_names"] = was
    report["remembered_name"] = [named["name"], again["name"]]
    if again["name"] != named["name"] or not again.get("remembered_name"):
        problems.append("remembered name: %s came back as %s" % (named["name"], again["name"]))
    return problems


def _try_exports(app, win, report):
    """File → Export: the routing table as CSV, everything as an Excel workbook, from the
    window's own menu actions' writer."""
    import zipfile
    problems = []
    folder = tempfile.mkdtemp()
    titles = [a.text() for a in win.export_actions.values()]
    if "Routing Table…" not in titles:
        problems.append("File → Export has no Routing Table (%s)" % titles)
    path = win.write_export(os.path.join(folder, "routing.csv"), "Routing")
    with open(path, encoding="utf-8-sig") as f:
        head = f.readline().strip()
    if head != "Receiver,Receive Channel,Transmitter,Transmit Channel,Protocol,Status,Severity":
        problems.append("routing CSV starts %r" % head)
    path = win.write_export(os.path.join(folder, "network"), None)  # gets its .xlsx
    try:
        names = zipfile.ZipFile(path).namelist()
    except (OSError, zipfile.BadZipFile) as err:
        return problems + ["Excel export: %s" % err]
    report["exports"] = [os.path.basename(path), len(names)]
    if "xl/worksheets/sheet6.xml" not in names:
        problems.append("Excel export: sheets %s" % names)
    return problems


def _try_clear_log_clears_errors(app, win, report):
    """Clear Log clears the errors that are records of events (counts like input errors and
    discards, devices that went offline); the ones the scan still finds stay; a count that
    goes up again shows again."""
    problems = []
    win.counter_state = errorcounts.new_state()  # (an earlier check cleared the Log)
    win._fill_issues()
    before = win.sidebar.problem_texts()
    counted = [t for t in before if "input errors" in t or "drops outbound" in t]
    if not counted:
        return ["Errors: no counter errors listed before clearing (%s)" % before[:4]]
    win.offline["dev-gone"] = {"name": "OLD-AMP", "about": "", "since": 0}
    win._fill_issues()
    before = win.sidebar.problem_texts()
    counted.append(next(t for t in before if t.startswith("OLD-AMP went offline")))
    win.log_page.clear()
    app.processEvents()
    after = win.sidebar.problem_texts()
    gone = [t for t in before if t not in after]
    report["clear_log_errors"] = [len(before), len(after), gone]
    if sorted(gone) != sorted(counted):
        problems.append("Clear Log cleared %s, not just the events %s" % (gone, counted))
    if not any("VLAN 99" in t for t in after):
        problems.append("Clear Log hid an error that is still true (the VLAN mismatch)")
    # The count goes up again: the error is back.
    issue = next(i for i in win.model["issues"] if "input errors" in i["text"])
    issue["counter"] = dict(issue["counter"], value=issue["counter"]["value"] + 5)
    win._fill_issues()
    if not any("input errors" in t and t.endswith("returned 1 time")
               for t in win.sidebar.problem_texts()):
        problems.append("a cleared count that went up again does not show as returned once")
    issue["counter"] = dict(issue["counter"], value=issue["counter"]["value"] - 5)
    win.counter_state = errorcounts.new_state()
    win._fill_issues()
    return problems


def _try_fresh_session(app, win, report):
    """Opening the app again (the Log not kept between sessions, the default): no devices
    from last time listed as offline, an empty Log, and nothing compared with the last
    session's map. Closing the app forgets the Log."""
    problems = []
    gone = dict(eventlog.compact(win.model))
    gone["devices"] = gone["devices"] + [{"id": "dev-old", "name": "OLD-STAGEBOX",
                                         "kind": "dante", "role": "", "ips": []}]
    win.settings.setValue("log_last_model", json.dumps(gone))
    win.settings.setValue("offline_devices", json.dumps(
        {"dev-older": {"name": "OLDER-AMP", "about": "", "since": 0}}))
    win.settings.setValue("event_log", json.dumps(
        [eventlog.entry("error", "OLDER-AMP", "Went offline")]))
    again = W.MainWindow({"load": None, "demo": True})
    again.engine = None  # no scanning: hand it the map the way a scan would
    try:
        again.log_scan(win.raw_model)
        again.set_model(win.raw_model)
        texts = again.sidebar.problem_texts()
        logged = [e["text"] for e in again.log_page.entries]
        report["fresh_session"] = [len(texts), len(logged)]
        stale = [t for t in texts + logged if "OLD" in t or "Since" in t]
        if again.offline or stale:
            problems.append("Reopened: last session's devices still shown: %s" % stale[:3])
    finally:
        again.close()
        again.deleteLater()
        app.processEvents()
    if win.settings.value("event_log") or win.settings.value("offline_devices"):
        problems.append("Closing the app kept the Log for next time")
    win.settings.remove("log_last_model")
    return problems


def _try_bridge(app, win, report, png):
    """The bridge (beta): only offered with Beta on; its window lists what it is waiting on,
    its channels and what it would announce, and Start stays off (groundwork)."""
    problems = []
    win.apply_prefs({"beta": False})
    if win.act_bridge.isVisible():
        problems.append("Bridge: offered with Beta off")
    win.apply_prefs({"beta": True, "beta_routing": True, "beta_bridge": False})
    if win.act_bridge.isVisible():
        problems.append("Bridge: offered with its own Beta box off")
    win.apply_prefs({"beta": True, "beta_routing": True, "beta_bridge": True})
    if not win.act_bridge.isVisible():
        return problems + ["Bridge: not offered with Beta on"]
    win.show_bridge()
    app.processEvents()
    w = win.bridge_window
    if w is None or not w.isVisible():
        return problems + ["Bridge: its window did not open"]
    keys = {c["key"]: c["state"] for c in w.results}
    report["bridge"] = [w.bridge.config.to_dict(), keys]
    if w.bridge.config.rate != 96000:  # the demo's Dante devices run at 96 kHz
        problems.append("Bridge: set to %s, not the network's 96 kHz" % w.bridge.config.rate)
    if keys.get("dante") != "ok" or keys.get("gptp") != "ok" or keys.get("engine") != "todo":
        problems.append("Bridge: checklist %s" % keys)
    if w.start.isEnabled():
        problems.append("Bridge: Start is on, but the engine is not built")
    if w.channels.rowCount() != 16 or "a=rtpmap:96 L24/96000/8" not in \
            w.announce.toPlainText():
        problems.append("Bridge: channels %d, announce %r" % (
            w.channels.rowCount(), w.announce.toPlainText()[:80]))
    w.to_milan.setValue(16)
    app.processEvents()
    if w.channels.rowCount() != 24:
        problems.append("Bridge: changing the channels did not update the map")
    w.grab().save(png.replace(".png", "-bridge.png"))
    w.close()
    return problems


def _try_flow_errors(app, win, report, png):
    """Flows: a receive channel with a problem shows it on its row (in its color, the problem
    named), and its device's row too."""
    problems = []
    win.tabs.setCurrentIndex(W.PAGES.index("Flows"))
    app.processEvents()
    model = win.routing_view.routing
    fill = next(d["id"] for d in win.model["devices"] if d["name"] == "AMP-FILL")
    rows = {model.rows[i]: i for i in range(len(model.rows))}
    if (fill, "In 1") not in rows:
        model.set_open(Qt.Vertical, fill, True) if hasattr(model, "set_open") else None
        rows = {model.rows[i]: i for i in range(len(model.rows))}
    channel, device = rows.get((fill, "In 1")), rows.get((fill, None))
    if channel is None or device is None:
        return ["Flows: AMP-FILL In 1 is not a row (%s)" % sorted(rows)[:5]]
    status = model.headerData(channel, Qt.Vertical, routing.STATUS_ROLE)
    color = model.headerData(channel, Qt.Vertical, Qt.ForegroundRole)
    device_color = model.headerData(device, Qt.Vertical, Qt.ForegroundRole)
    tip = model.headerData(channel, Qt.Vertical, Qt.ToolTipRole) or ""
    report["flow_row_status"] = [status, tip]
    red = QColor(theme.STATUS["error"])
    if not status or status[0] != "error" or "Receiver out of flows" not in status[1] or \
            color != red or device_color != red or "out of flows" not in tip:
        problems.append("Flows: AMP-FILL In 1 does not show its error (%s, %s)" % (status, tip))
    ok = rows.get((fill, "In 2"))
    if ok is not None and model.headerData(ok, Qt.Vertical, Qt.ForegroundRole) is not None:
        problems.append("Flows: a channel with no problem is colored")
    win.routing_view.scrollTo(model.index(max(0, device), 0))
    app.processEvents()
    win.grab().save(png.replace(".png", "-flow-errors.png"))
    win.tabs.setCurrentIndex(0)
    return problems


def _try_settings(app, win, report, png):
    """Settings: every page there; its values take effect; Beta's lock keeps routing and
    cable tests off the network until changing devices is allowed (flashing still works)."""
    from PySide6.QtWidgets import QMessageBox
    problems = []
    dialog = W.SettingsDialog(dict(win.options, **win.prefs_now()), win, "Beta",
                              list(W.WORKSPACES))
    dialog.show()
    app.processEvents()
    dialog.grab().save(png.replace(".png", "-settings.png"))
    # Device Logins: a login for a particular device comes back in the scan options.
    dialog._add_login_row({"device": "AMP-SUB", "kind": "powersoft", "user": "admin",
                           "password": "secret"})
    dialog.show_page("Device Logins")
    app.processEvents()
    dialog.grab().save(png.replace(".png", "-settings-logins.png"))
    if dialog.options()["logins"][-1:] != [{"device": "AMP-SUB", "kind": "powersoft",
                                            "user": "admin", "password": "secret"}]:
        problems.append("Settings: Device Logins gave %s" % dialog.options()["logins"])
    # The lock: off, the cable test cannot be chosen.
    # Beta: each feature its own box, all of them locked with Beta off.
    dialog.show_page("Beta")
    dialog.beta.setChecked(True)
    dialog.beta_routing.setChecked(True)
    dialog.beta_bridge.setChecked(False)
    dialog.cable.setChecked(False)
    if not dialog.beta_routing.isEnabled() or dialog.write_community.isEnabled():
        problems.append("Settings: Beta's features do not follow their own boxes")
    values = dialog.values()
    if not values["beta_routing"] or values["beta_bridge"] or \
            dialog.options()["cable_test"] != "off":
        problems.append("Settings: Beta features %s"
                        % str([values["beta_routing"], values["beta_bridge"]]))
    dialog.beta.setChecked(False)
    if dialog.beta_routing.isEnabled() or dialog.cable.isEnabled():
        problems.append("Settings: with Beta off, changing devices could still be turned on")
    dialog.text_size.setCurrentIndex(dialog.text_size.findData("large"))
    dialog.blink.setChecked(False)
    dialog.show_page("Switches")
    app.processEvents()
    dialog.grab().save(png.replace(".png", "-settings-switches.png"))
    win.apply_prefs(dialog.values())
    dialog.close()
    dialog.deleteLater()
    app.processEvents()
    if Blinker.shared().timer.isActive() or not Blinker.shared().on:
        problems.append("Settings: lights still flash with flashing off")
    if win.changes_allowed():
        problems.append("Settings: changes still allowed after turning Beta off")
    # Locked: a routing click is refused, and nothing is sent.
    sent = []
    real_route = win.engine.route
    win.engine.route = lambda request: sent.append(request) or "sent"
    told = []
    real_exec = QMessageBox.exec
    QMessageBox.exec = lambda self: told.append(self.text()) or 0
    try:
        ids = {d["name"]: d["id"] for d in win.model["devices"]}
        win._told_locked_routing = False
        win.route(ids["AMP-SUB"], "In 2", ids["FOH-CONSOLE"], "L", True)
        win.route_batch([(ids["AMP-SUB"], "In 2", ids["FOH-CONSOLE"], "L", True)])
        _wait(app, lambda: False, 0.3)
    finally:
        QMessageBox.exec = real_exec
        win.engine.route = real_route
    report["locked"] = [len(sent), len(told), win.mode_label.text()]
    if sent or len(told) != 1 or "Settings" not in win.mode_label.text():
        problems.append("Beta lock: sent %s, told %d times, status %r" % (
            sent, len(told), win.mode_label.text()))
    # Flash (the "ping") still works with changes locked.
    win.select("device", ids["AMP-SUB"])
    if "Working offline" in win.details.note.text() or not win.act_flash.isEnabled():
        problems.append("Flash is locked too")
    # Back as it was.
    win.apply_prefs({"beta": True, "beta_routing": True, "beta_bridge": True,
                     "text_size": "default", "blink": True})
    return problems


def _try_device_columns(app, win, report, png):
    """Devices: what matters first (name, status, type, IP, switch port, model), in view
    without scrolling beside the sidebar and Details; rate, clock and channels next."""
    problems = []
    win.tabs.setCurrentWidget(win.devices_table)
    app.processEvents()
    model = win.devices_model
    headers = [model.horizontalHeaderItem(c).text() for c in range(model.columnCount())]
    report["device_columns"] = headers
    key = ["Name", "Status", "Type", "IP", "Switch", "Model"]
    if headers[:len(key)] != key:
        problems.append("Devices: columns %s" % headers)
    # (Name to Switch must fit: other systems' fonts are wider than this one's.)
    width = sum(win.devices_table.columnWidth(c) for c in range(len(key) - 1))
    report["device_key_width"] = [width, win.devices_table.viewport().width()]
    if width > win.devices_table.viewport().width():
        problems.append("Devices: the key columns need %d px, the table shows %d" % (
            width, win.devices_table.viewport().width()))
    win.grab().save(png.replace(".png", "-devices.png"))
    win.tabs.setCurrentIndex(0)
    return problems


def _try_offline(app, win, report, png):
    """Offline mode: go offline, add a virtual device through its dialog, route it, take a
    device out; back online, the scan is compared with the design."""
    problems = []
    win.act_offline.setChecked(True)
    app.processEvents()
    if not win.offline_mode or win.connection()[0] != "offline":
        problems.append("Work Offline: still online (%s)" % (win.connection(),))
    mon = next(s for s in win.raw_model["switches"] if s["name"] == "SW-MON")
    dialog = offlinedialogs.AddDeviceDialog(win.raw_model, mon["id"], win)
    dialog.preset.setCurrentIndex(1)  # Yamaha CL5
    dialog.port.setValue(14)
    dialog._add()
    added = dialog.device
    dialog.deleteLater()
    if not added or (added["name"], added.get("role"), added["tx_count"]) != (
            "CL5-1", "Console", 64):
        return problems + ["Add Virtual Device: %s"
                           % (added and (added["name"], added.get("role")),)]
    win.design_dirty = True
    win.set_model(win.raw_model)
    app.processEvents()
    if added["id"] not in win.view.map.rows:
        problems.append("the virtual CL5-1 is not on the map")
    ids = {d["name"]: d["id"] for d in win.model["devices"]}
    win.route(added["id"], "01", ids["STAGEBOX-1"], "01", True)
    win.remove_virtual(ids["ULXD-RX"])
    if not routes.connected(win.model, added["id"], "01", ids["STAGEBOX-1"], "01"):
        problems.append("offline routing to the virtual CL5-1 did not take")
    win.tabs.setCurrentIndex(0)
    win.select("device", added["id"], True)
    app.processEvents()
    win.grab().save(png.replace(".png", "-offline.png"))
    # Back online: the Offline and Online window (answered here, not shown).
    seen = []
    shown = resolvewindow.ResolveWindow.exec

    def answer(window):
        for r in window.pages["Devices"]:
            d = r["pair"]["offline"] or r["pair"]["online"]
            if r["kind"] != "matched":
                seen.append("%s: %s" % (r["kind"], d["name"]))
        window.todo = resolve.plan(window.pages, window.live)
        return QDialog.Accepted
    resolvewindow.ResolveWindow.exec = answer
    generation = win.generation
    try:
        win.act_offline.setChecked(False)
        _wait(app, lambda: seen or (win.generation != generation and not win.scanning), 30)
        _wait(app, lambda: bool(seen), 3)
    finally:
        resolvewindow.ResolveWindow.exec = shown
    report["offline_compare"] = seen
    want = ["offline only: CL5-1", "online only: ULXD-RX"]
    if win.offline_mode or not all(w in seen for w in want):
        problems.append("back online: the Offline and Online window showed %s" % seen)
    # The route to CL5-1 was kept (waiting); a scan that finds CL5-1 offers it.
    kept = [r for r in win.waiting_routes if r["rx"] == "CL5-1"]
    if not kept:
        return problems + ["the route to the virtual CL5-1 was not kept: %s"
                           % win.waiting_routes]
    found = copy.deepcopy(win.raw_model)
    host = next(d for d in found["devices"] if d.get("dante") and d.get("rx_channels") and
                d["name"] != "STAGEBOX-1")
    host.update(name="CL5-1", original_name="CL5-1")
    win._check_waiting(found)
    if len(win.waiting_ready) != 1 or "waiting: CL5-1" not in win.conn_label.text():
        return problems + ["the waiting route was not offered: %s" % win.conn_label.text()]
    sent = []
    batch = win.route_batch

    def push(window):
        window.todo = resolve.plan(window.pages, window.live)
        return QDialog.Accepted
    resolvewindow.ResolveWindow.exec = push
    win.route_batch = sent.extend
    keep_model = win.raw_model
    win.raw_model = found
    try:
        win.open_waiting()
    finally:
        resolvewindow.ResolveWindow.exec = shown
        win.route_batch = batch
        win.raw_model = keep_model
    report["waiting_pushed"] = sent
    if [c[0] for c in sent] != [host["id"]] or any(r["rx"] == "CL5-1"
                                                   for r in win.waiting_routes):
        problems.append("Waiting Routes: pushed %s, still waiting %s"
                        % (sent, win.waiting_routes))
    return problems


def _try_lights(app, win, report):
    """Error and warning lights flash together; hovering a device shows its problems."""
    from .widgets import Blinker
    problems = []
    fill = next(d for d in win.model["devices"] if d["name"] == "AMP-FILL")
    row = win.view.map.rows.get(fill["id"])
    if row is None:
        return ["map: AMP-FILL is not drawn"]
    beat = Blinker.shared()
    seen = set()
    # AMP-FILL has an error (audio stopped): its whole row flashes, its light stays lit.
    # RECORD-PC has warnings only: its light flashes, its row stays still.
    record = next(d for d in win.model["devices"] if d["name"] == "RECORD-PC")
    warn = win.view.map.rows.get(record["id"])
    fill_row = next(r for r in range(win.devices_model.rowCount())
                    if win.devices_model.item(r, 0).text() == "AMP-FILL")
    tints, table, warn_lights, warn_tints = set(), set(), set(), set()
    running = beat.timer.isActive()
    beat.timer.stop()  # (two beats by hand: its own timer would add a third between them)
    for _ in range(2):
        beat._beat()
        app.processEvents()
        seen.add(row._light().alpha())
        tints.add(row._flash().alpha())
        table.add(win.devices_model.item(fill_row, 4).background().color().alpha())
        warn_lights.add(warn._light().alpha())
        warn_tints.add(warn._flash().alpha())
    if running:
        beat.timer.start(600)
    report["light_alphas"] = [sorted(seen), sorted(tints), sorted(warn_lights),
                              sorted(warn_tints)]
    if len(tints) != 2 or len(table) != 2:
        problems.append("AMP-FILL's error does not flash its whole row: map %s, Devices %s"
                        % (sorted(tints), sorted(table)))
    if seen != {255}:
        problems.append("AMP-FILL's error light should stay lit: %s" % sorted(seen))
    if len(warn_lights) != 2 or warn_tints != {0}:
        problems.append("RECORD-PC's warning: light %s, row %s (the light should flash, the "
                        "row stay still)" % (sorted(warn_lights), sorted(warn_tints)))
    if "out of flows" not in row.toolTip():
        problems.append("hovering AMP-FILL on the map does not show its error")
    items = [win.sidebar.sections["devices"].child(i).child(j)
             for i in range(win.sidebar.sections["devices"].childCount())
             for j in range(win.sidebar.sections["devices"].child(i).childCount())]
    side = next((i for i in items if i.text(0) == "AMP-FILL"), None)
    if side is None or "out of flows" not in side.toolTip(0):
        problems.append("hovering AMP-FILL in the sidebar does not show its error")
    return problems


def _try_errors_window(app, win, report):
    """View → Errors Window: every problem in full, errors in their color; Clear Log."""
    problems = []
    win.act_errors.trigger()
    app.processEvents()
    box = win.errors_window
    rows = box.count() if box else 0
    report["errors_window"] = rows
    if not box or not box.isVisible() or rows != len(win.model["issues"]):
        problems.append("Errors window: %d rows for %d problems"
                        % (rows, len(win.model["issues"])))
    elif not box.lines[0].startswith("Error"):
        problems.append("Errors window: errors are not first")
    elif "it does not cross that link" not in box.text():
        problems.append("Errors window: a problem is not there in full")
    if box:
        box.close()
    saved = list(win.log_page.entries)
    win.act_clear_log.trigger()
    if win.log_page.entries:
        problems.append("Edit → Clear Log left %d entries" % len(win.log_page.entries))
    win.log_page.set_entries(saved)
    return problems


def _try_networks(app, win, report):
    """The Map menu's networks: choosing one shows it once, and only it is ticked."""
    problems = []
    calls = []
    show = win.show_network
    win.show_network = lambda k: (calls.append(k), show(k))
    try:
        for key in ("both", "secondary", "primary"):
            calls.clear()
            win.net_actions[key].trigger()
            app.processEvents()
            ticked = [k for k, act in win.net_actions.items() if act.isChecked()]
            if calls != [key] or ticked != [key] or win.network_view != key:
                problems.append("Map > %s network: shown %s, ticked %s" % (key, calls, ticked))
    finally:
        del win.show_network
    report["networks_menu"] = not problems
    return problems


def _try_route_click(app, win, report):
    """A click between two channels in the routing grid subscribes one to the other (on the
    demo network, through the engine like a real one); a second click clears it."""
    problems = []
    grid = win.routing_view.routing

    def find():
        """The grid's (row, column) for AMP-FILL In 2 from FOH-CONSOLE L (None if not shown)."""
        row = next((i for i, (d, ch) in enumerate(grid.rows)
                    if grid.names.get(d) == "AMP-FILL" and ch == "In 2"), None)
        col = next((i for i, (d, ch) in enumerate(grid.cols)
                    if grid.names.get(d) == "FOH-CONSOLE" and ch == "L"), None)
        return row, col

    def wait(want):
        """Wait up to 5 s for that crosspoint to be routed (want True) or not."""
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            row, col = find()
            if row is not None and col is not None and \
                    bool(grid.data(grid.index(row, col), routing.MARK_ROLE)) == want:
                return True
            time.sleep(0.05)
        return False

    results = []
    for want in (True, False):
        row, col = find()
        if row is None or col is None:
            problems.append("routing grid: no AMP-FILL In 2 / FOH-CONSOLE L to click")
            break
        win.routing_view.clicked.emit(grid.index(row, col))
        results.append(wait(want))
    report["route_click"] = results
    if results != [True, True]:
        problems.append("routing grid: clicking AMP-FILL In 2 × FOH-CONSOLE L gave %s"
                        % results)
    if not any("AMP-FILL In 2 ← FOH-CONSOLE L" in e["text"] for e in win.log_page.entries):
        problems.append("routing change is not in the Log")
    return problems


def _try_connections(app, win, report, png):
    """The Connections page: talkers left, listeners right, a line per flow; in Channels
    mode a line per channel, and a drag from a talker's channel to a listener's connects."""
    problems = []
    page = win.connections_page
    canvas = page.canvas
    win.tabs.setCurrentWidget(page)
    app.processEvents()
    page.mode_buttons[0].click()
    app.processEvents()
    flows = sum(1 for f in win.model["flows"]
                if any(c.device["id"] == f["tx"] for c in canvas.talkers) and
                any(c.device["id"] == f["rx"] for c in canvas.listeners))
    report["connections"] = [len(canvas.talkers), len(canvas.listeners), len(canvas.lines)]
    if not canvas.talkers or not canvas.listeners or len(canvas.lines) != flows:
        problems.append("Connections: %s for %d flows" % (report["connections"], flows))
    win.grab().save(png.replace(".png", "-connections.png"))
    page.mode_buttons[1].click()
    app.processEvents()
    if len(canvas.lines) <= flows:  # some flows carry several channels
        problems.append("Connections, Channels mode: only %d lines" % len(canvas.lines))
    asked = []
    canvas.routeRequested.disconnect()
    canvas.routeRequested.connect(lambda *a: asked.append(a))
    foh = next(c for c in canvas.talkers if c.device["name"] == "FOH-CONSOLE")
    fill = next(c for c in canvas.listeners if c.device["name"] == "AMP-FILL")
    canvas.drag = (foh, "L")
    target = QPointF(fill.rect.center().x(), fill.channel_y("In 3", True))
    canvas.mouseReleaseEvent(QMouseEvent(QMouseEvent.MouseButtonRelease, target, target,
                                         Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    canvas.routeRequested.disconnect()
    canvas.routeRequested.connect(win.route)
    if asked != [(fill.device["id"], "In 3", foh.device["id"], "L", True)]:
        problems.append("Connections: dragging FOH-CONSOLE L onto AMP-FILL In 3 asked %s"
                        % asked)
    win.grab().save(png.replace(".png", "-connections-channels.png"))
    page.mode_buttons[0].click()
    win.tabs.setCurrentIndex(0)
    return problems


def _try_routing_file(app, win, report):
    """Save Routing, change a connection, Load Routing: back as it was."""
    problems = []
    handle, path = tempfile.mkstemp(suffix=".json")
    os.close(handle)
    with open(path, "w") as f:
        json.dump(routes.snapshot(win.model), f)
    fill = next(d for d in win.model["devices"] if d["name"] == "AMP-MAIN-L")

    def routed():
        """Whether AMP-MAIN-L's In 1 receives anything now."""
        return any(f["rx"] == fill["id"] and any(c["rx"] == "In 1" for c in f["channels"])
                   for f in win.model["flows"])

    def wait(want):
        """Wait up to 5 s for routed() to become want."""
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            if routed() == want:
                return True
            time.sleep(0.05)
        return False

    was = routed()
    win.route(fill["id"], "In 1", None, None, False)
    cleared = wait(False)
    win.load_routing(path, ask=False)
    back = wait(was)
    report["routing_file"] = [was, cleared, back]
    if not (was and cleared and back):
        problems.append("Save / Load Routing: AMP-MAIN-L In 1 routed %s, cleared %s, back %s"
                        % (was, cleared, back))
    os.remove(path)
    return problems


def _try_placing(app, win, report):
    """A device dragged onto an access point lands under it, and goes back again."""
    problems = []
    talkback = next(d for d in win.model["devices"] if d["name"] == "TALKBACK")
    ap = next(d for d in win.model["devices"] if d["name"] == "u6-lite-foh.venue.lan")
    win.show_network("both")
    win.view.deviceDropped.emit(talkback["id"], ap["id"])
    app.processEvents()
    hub = next((h for h in win.view.map.layout.hubs if h.id == ap["id"]), None)
    under = [d["name"] for d, _ in hub.devices] if hub else []
    report["placed_under_ap"] = "TALKBACK" in under
    if "TALKBACK" not in under:
        problems.append("dropping TALKBACK on the access point did not put it there")
    win.place(win._device(talkback["id"]), None)
    hub = next((h for h in win.view.map.layout.hubs if h.id == ap["id"]), None)
    if hub and "TALKBACK" in [d["name"] for d, _ in hub.devices]:
        problems.append("TALKBACK did not go back")
    win.show_network("primary")
    return problems


def _try_toolbar_and_sorting(app, win, report):
    """The page switcher in the middle of the window; IPs sorted as numbers."""
    import ipaddress
    problems = []
    center = win.pages.mapTo(win, win.pages.rect().center()).x()
    report["pages_off_center"] = center - win.width() // 2
    # Centered while each side of the toolbar fits in half the room beside the pages; else
    # (wider fonts, Windows) as near as the wider side lets it.
    from .window import _natural
    left, pages, right = win.tool_row.sides
    free = max(0, win.tool_row.width() - pages.sizeHint().width() - 36)
    allowed = 4 + max(0, max(_natural(left), _natural(right)) - free // 2)
    if abs(report["pages_off_center"]) > allowed:
        problems.append("page switcher %d px off center" % report["pages_off_center"])
    model = win.devices_model
    ip_column = next(c for c in range(model.columnCount())
                     if model.horizontalHeaderItem(c).text() == "IP")
    win.devices_table.sortByColumn(ip_column, Qt.AscendingOrder)
    proxy = win.devices_proxy
    ips = [proxy.index(r, ip_column).data() for r in range(proxy.rowCount())]
    ips = [ip.split(",")[0] for ip in ips if ip]
    if ips != sorted(ips, key=lambda ip: ipaddress.ip_address(ip)):
        problems.append("IPs not in number order: %s" % ips[:6])
    win.devices_table.sortByColumn(1, Qt.AscendingOrder)  # Status: errors first
    first = proxy.index(0, 1).data() or ""
    fill = next((proxy.index(r, 1).data() for r in range(proxy.rowCount())
                 if proxy.index(r, 0).data() == "AMP-FILL"), "")
    report["status_column"] = [first, fill]
    if "error" not in first or "error" not in fill:
        problems.append("Devices Status column: first %r, AMP-FILL %r" % (first, fill))
    win.devices_table.sortByColumn(0, Qt.AscendingOrder)
    return problems


def _try_audio_only(app, win, report):
    """Audio devices only: no computer, router or printer left on the map or in Devices."""
    problems = []
    win.act_audio.setChecked(True)
    win._audio_only()
    app.processEvents()
    kinds = {d["id"]: d["kind"] for d in win.model["devices"]}
    on_map = [i for i in win.view.map.rows if kinds.get(i) in layout.HIDDEN_KINDS]
    in_table = [win.devices_model.item(r, 0).text() for r in range(win.devices_model.rowCount())
                if kinds.get(win.devices_model.item(r, 0).data(Qt.UserRole))
                in layout.HIDDEN_KINDS]
    report["audio_only"] = [len(win.view.map.rows), win.devices_model.rowCount()]
    if on_map or in_table or not win.view.map.rows:
        problems.append("Audio View still shows %s" % (on_map + in_table)[:5])
    win.act_audio.setChecked(False)
    win._audio_only()
    return problems


def _try_network_tools(app, win, report, png):
    """Network Tools: Trace Path lights the way on the map and lists it; Look Up Name and
    Ping answer in the results window; selecting something else puts the path away."""
    from PySide6.QtWidgets import QInputDialog
    problems = []
    win.tabs.setCurrentIndex(0)
    ids = {d["name"]: d["id"] for d in win.model["devices"]}
    win.select("device", ids["FOH-CONSOLE"])
    real = QInputDialog.getItem
    QInputDialog.getItem = staticmethod(lambda *a, **k: ("MON-DESK", True))
    try:
        win.trace_path()
    finally:
        QInputDialog.getItem = real
    app.processEvents()
    names = [h["name"] for h in win.path or []]
    lit = [i for i, h in win.view.map.hubs.items() if h.selected]
    report["trace_path"] = [names, len(lit)]
    if names != ["FOH-CONSOLE", "SW-FOH", "SW-STAGE", "SW-MON", "MON-DESK"] or len(lit) != 3:
        problems.append("Trace Path: %s, %d switches lit" % (names, len(lit)))
    mon = next(s["id"] for s in win.model["switches"] if s["name"] == "SW-MON")
    link = win.view.map.links.get(mon)
    if link and link["paths"][0].pen().color() != win.colors["accent"]:
        problems.append("Trace Path: the cable to SW-MON is not lit")
    win.tool("lookup", "AMP-SUB", "192.168.10.33")
    _wait(app, lambda: win.tools_window is not None and "AMP-SUB" in
          win.tools_window.text.toPlainText(), 3)
    text = win.tools_window.text.toPlainText() if win.tools_window else ""
    if "Trace Path FOH-CONSOLE → MON-DESK" not in text or "Look Up Name AMP-SUB" not in text:
        problems.append("Network Tools window: %r" % text[-300:])
    win.grab().save(png.replace(".png", "-path.png"))
    win.tools_window.close()
    win.select("device", ids["AMP-SUB"])
    if win.path is not None or any(h.selected for h in win.view.map.hubs.values()):
        problems.append("Trace Path: still lit after selecting something else")
    return problems


def _try_internet(app, win, report, png):
    """Settings → Map → Internet (off at first): a node of its own joined to the router, with
    the provider, address and response time; clicking it shows them; turned off, it is gone
    (and remembered)."""
    problems = []
    if not win.view.map.gear_nodes:  # the original map style has no router node to hang it on
        return [] if not win.act_internet.isVisible() else ["Internet: offered, cannot be shown"]
    win.tabs.setCurrentIndex(0)
    if not win.act_internet.isChecked():
        win.act_internet.trigger()
    app.processEvents()
    item = win.view.map.hubs.get(W.INTERNET)
    report["internet"] = item and item.subtitle
    if not item or item.title != "ISP · Demo ISP" or "ms" not in item.subtitle:
        problems.append("Internet: %s" % (item and item.subtitle))
    router = next(d["id"] for d in win.model["devices"] if d.get("role") == "Router")
    hubs = {h.id: h for h in (win.view.map.layout.hubs if win.view.map.layout else [])}
    hub = hubs.get(W.INTERNET)
    # The demo's router hangs off SW-FOH (the venue's office network): the Internet hangs
    # from it there, and the switch tree keeps its shape (layout tests cover the router on top).
    if hub is None or hubs.get(router) is None or hub.parent is not hubs[router]:
        problems.append("Internet: not joined to the router")
    win.select("hub", W.INTERNET)
    if not win.details.title.text().startswith("ISP") or \
            "203.0.113.45" not in win.details.body.toPlainText():
        problems.append("Internet: its details do not show its address")
    win.grab().save(png.replace(".png", "-internet.png"))
    win.act_internet.trigger()  # off
    app.processEvents()
    if W.INTERNET in win.view.map.hubs or win.settings.value("show_internet", type=bool):
        problems.append("Internet: still shown after turning it off")
    win.select(None, None)
    return problems


def _try_switch_sections(app, win, report, png):
    """Switches: Statistics (packets by kind per port) and Health (CPU, sensors, a weak SFP),
    one at a time from the segmented control; picking a port goes back to Ports."""
    problems = []
    page = win.switches_page
    stage = next(s for s in win.model["switches"] if s["name"] == "SW-STAGE")
    win.show_switch(stage["id"])
    page.show_section("Statistics")
    app.processEvents()
    if not page.parts["Statistics"].isVisible() or page.parts["Ports"].isVisible():
        problems.append("Switches: Statistics did not replace Ports")
    report["switch_stats"] = page.stats_model.rowCount()
    if page.stats_model.rowCount() < 5 or " / " not in page.stats_model.item(0, 3).text():
        problems.append("Switches → Statistics: %d rows" % page.stats_model.rowCount())
    win.grab().save(png.replace(".png", "-switch-stats.png"))
    page.show_section("Health")
    app.processEvents()
    rows = [[page.health_model.item(r, c).text() for c in range(4)]
            for r in range(page.health_model.rowCount())]
    cpu = page.health_values["CPU"][1]
    report["switch_health"] = [cpu.text(), rows]
    if not cpu.isVisible() or "%" not in cpu.text() or \
            ["SFP 1 Rx Power", "SFP received", "-15.8 dBm", "Weak light"] not in rows:
        problems.append("Switches → Health: %s" % rows)
    win.grab().save(png.replace(".png", "-switch-health.png"))
    page.select_port("1")
    if page.section != "Ports":
        problems.append("Switches: picking a port did not go back to Ports")
    return problems


def _try_menus(win, report):
    """The right-click menus: what is in them."""
    from PySide6.QtCore import QPoint

    def items(menu):
        """The menu's items' text, separators left out."""
        return [a.text() for a in menu.actions() if a.text()]
    d = next(x for x in win.model["devices"] if x["name"] == "AMP-MAIN-L")
    device = items(win._device_menu(d["id"], QPoint(), show=False))
    hub = items(win._hub_menu(win.model["switches"][0]["id"], QPoint(), show=False))
    background = items(win._background_menu(QPoint(), show=False))
    report["menus"] = {"device": device, "switch": hub, "map": background}
    bar = {m.title().replace("&", ""): [a.text() for a in m.actions() if a.text()]
           for m in (a.menu() for a in _menu_bar(win).actions()) if m}
    report["menu_bar"] = list(bar)
    problems = []
    for menu, want in ((device, ["Rename…", "Flash Front Panel", "Copy IP Address",
                                 "Show on Map", "Network Tools"]),
                       (hub, ["Ports and VLANs…", "Copy IP Address", "Network Tools"]),
                       (background, ["Zoom to Fit", "Find Device…", "Rescan"])):
        missing = [w for w in want if not any(t.startswith(w) for t in menu)]
        if missing:
            problems.append("right-click menu without %s" % missing)
    view = bar.get("View", [])
    if "Dark Theme" in view or "Network" not in view or view.count("Enter Full Screen") > 1:
        problems.append("View menu: %s" % view)
    # View holds the window (pages, panels); Map holds the map (view, network, overlays, zoom).
    map_menu = bar.get("Map", [])
    if not all(w in map_menu for w in ("Network View", "PA View", "Comms View",
                                       "Primary Network", "Map Overlays", "Zoom to Fit")) or \
            any(w in view for w in ("Network View", "Map Overlays", "Zoom to Fit")):
        problems.append("Map menu: %s; View menu: %s" % (map_menu, view))
    if not any(t.startswith("Use Company Profile") for t in bar.get("File", [])):
        problems.append("File menu without Use Company Profile")
    if list(bar) != ["File", "Edit", "Scan", "Network Tools", "View", "Map", "Workspace",
                     "Window", "Help"]:
        problems.append("menu bar: %s" % list(bar))
    for menu, want in (("File", ["Open Map…", "Open Recent", "Close Window", "Save Map",
                                 "Save Map As…"]),
                       ("Edit", ["Undo", "Copy", "Paste", "Select All", "Find"]),
                       ("Window", ["Minimize", "Zoom", "Bring All to Front"]),
                       ("Help", ["Network Mapper Help", "Keyboard Shortcuts"])):
        missing = [w for w in want if w not in bar.get(menu, [])]
        if missing:
            problems.append("%s menu without %s" % (menu, missing))
    return problems


_OUT = []  # everything printed, also written next to the pictures (a windowed app has no console)


def _say(text):
    """Print a line of the report (and keep it in _OUT); no console is fine too."""
    _OUT.append(text)
    try:
        print(text, flush=True)
    except (AttributeError, OSError, ValueError):
        pass


def _preview(widget, label):
    """With NM_PREVIEW set: print a small JPEG of the window as base64, for reviewing a build
    whose pictures cannot be downloaded."""
    import base64
    import os
    if not os.environ.get("NM_PREVIEW"):
        return
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    img = widget.grab().toImage().scaledToWidth(960, Qt.SmoothTransformation)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "JPG", 70)
    _say("PREVIEW-BEGIN %s" % label)
    text = base64.b64encode(bytes(data)).decode()
    for i in range(0, len(text), 4000):
        _say(text[i:i + 4000])
    _say("PREVIEW-END")


def run(app, options, png):
    """Run every check, saving pictures and a -report.txt next to png. Returns the exit
    code: 0 if everything passed, else 1."""
    del _OUT[:]
    # Never touch the real settings: use a throwaway place for them.
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tempfile.mkdtemp())
    report = {}
    win = W.MainWindow({"demo": True})
    win.resize(1440, 900)
    win.show()
    # The routing checks change (demo) devices: allowed here, as Settings > Beta would.
    win.apply_prefs({"beta": True, "beta_routing": True, "beta_bridge": True}, initial=True)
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
        report["platform"] = app.platformName()
        report["font_families"] = len(QFontDatabase.families())
        report["font"] = app.font().family()
        report["text_pixels"] = _text_renders(win)
        # The network cards are listed in the background: wait for the list.
        _wait(app, lambda: win.iface_box.count() >= 1, 15)
        report["connection"] = win.connection()
        report["network_cards"] = win.iface_box.count() - 1
        if win.connection()[0] != "ok" or win.iface_box.count() < 1:
            problems.append("connection shows %s" % (win.connection(),))
        if report["text_pixels"] < 2000:
            problems.append("no text in the window (%d pixels)" % report["text_pixels"])
        _preview(win, "demo")
        problems += _try_navigation(app, win, report)
        problems += _try_rename(app, win, report)
        problems += _try_menus(win, report)
        problems += _try_audio_only(app, win, report)
        problems += _try_toolbar_and_sorting(app, win, report)
        problems += _try_gear_colors(win, report)
        problems += _try_sidebar(app, win, report)
        problems += _try_zoom_buttons(app, win, report)
        problems += _try_pa_view(app, win, report)
        problems += _try_network_switch_without_secondary(app, win, report)
        problems += _try_lights(app, win, report)
        problems += _try_readable(app, win, report, png)
        problems += _try_clock(app, win, report, png)
        problems += _try_errors_window(app, win, report)
        problems += _try_networks(app, win, report)
        problems += _try_log(app, win, report, png)
        problems += _try_placing(app, win, report)
        problems += _try_routing(app, win, report, png)
        problems += _try_flows_empty(app, win, report)
        problems += _try_connections(app, win, report, png)
        problems += _try_routing_file(app, win, report)
        problems += _try_workspaces(app, win, report)
        problems += _try_device_columns(app, win, report, png)
        problems += _try_settings(app, win, report, png)
        problems += _try_flow_errors(app, win, report, png)
        problems += _try_bridge(app, win, report, png)
        problems += _try_clear_log_clears_errors(app, win, report)
        problems += _try_fresh_session(app, win, report)
        problems += _try_exports(app, win, report)
        problems += _try_overlays(app, win, report, png)
        problems += _try_network_tools(app, win, report, png)
        problems += _try_beta_off_sends_nothing(app, win, report)
        problems += _try_drag_switch(app, win, report)
        win.selftest_png = png
        problems += _try_report(app, win, report)
        problems += _try_bug_report(app, win, report)
        problems += _try_remembered_name(app, win, report)
        problems += _try_internet(app, win, report, png)
        problems += _try_live_events(app, win, report)
        problems += _try_offline(app, win, report, png)
        win.grab().save(png.replace(".png", "-find.png"))
        win.search_field.clear()
        win.view.fit()
        foh = next(s for s in win.model["switches"] if s["name"] == "SW-FOH")
        win.show_switch(foh["id"])
        app.processEvents()
        page = win.switches_page
        report["switch_ports"] = page.ports_model.rowCount()
        report["switch_vlans"] = page.vlans_model.rowCount()
        if report["switch_ports"] != len(foh["ports"]) or report["switch_vlans"] != 4:
            problems.append("switch tab: %d ports, %d VLANs"
                            % (report["switch_ports"], report["switch_vlans"]))
        plate = page.faceplate
        report["faceplate"] = len(plate.ports)
        if len(plate.ports) != len(foh["ports"]):
            problems.append("front panel: %d ports of %d" % (len(plate.ports), len(foh["ports"])))
        five = next((e for e in plate.ports if e[0] == "5"), None)
        if five:
            QTest.mouseClick(plate, Qt.LeftButton, Qt.NoModifier, five[3].center().toPoint())
            app.processEvents()
            rows = page.ports_table.selectionModel().selectedRows()
            if not rows or rows[0].data() != "Port 5":
                problems.append("clicking port 5 on the front panel did not select its row")
        win.show_switch(foh["id"], 1)  # Show Switch Port: FOH-CONSOLE's
        app.processEvents()
        rows = page.ports_table.selectionModel().selectedRows()
        if not rows or rows[0].data() != "Port 1" or plate.selected != "1":
            problems.append("Show Switch Port did not pick out Port 1: %s %s" % (
                [r.data() for r in rows], plate.selected))
        if page.ports_model.horizontalHeaderItem(1).text() != "Connected To":
            problems.append("switch tab: a Description column is back")
        win.grab().save(png.replace(".png", "-switch.png"))
        _preview(win, "switch")
        problems += _try_switch_sections(app, win, report, png)
        win.tabs.setCurrentWidget(win.view)
    win.engine = None  # no more polling: show our own map from here on
    large = topology.build(demo.large())
    win.set_model(large)
    _wait(app, lambda: False, 0.5)
    win.grab().save(png.replace(".png", "-large-start.png"))  # how a big map first opens
    win.view.fit()
    _wait(app, lambda: False, 0.3)
    big = _drawing_problems(win)
    problems += big
    report["large_devices"] = len(win.view.map.rows)
    report["large_switches"] = sum(1 for h in win.view.map.layout.hubs if not h.cloud)
    win.grab().save(png.replace(".png", "-large.png"))
    _preview(win, "large")
    W.render_scene(win.view.map, 0.5).save(png.replace(".png", "-large-map.png"))
    edge = next(s for s in large["switches"] if s["name"] == "SW-EDGE-01")
    win.show_switch(edge["id"])
    _wait(app, lambda: False, 0.3)
    table = win.switches_page.ports_table
    rows = table.model().rowCount()
    report["large_switch_ports"] = rows
    shown = table.viewport().height() >= sum(table.rowHeight(r) for r in range(rows))
    if rows != len(edge["ports"]) or not shown:
        problems.append("switch tab: %d of %d ports, all shown: %s"
                        % (rows, len(edge["ports"]), shown))
    win.grab().save(png.replace(".png", "-large-switch.png"))
    win.tabs.setCurrentWidget(win.view)
    for dark in (False,):
        win._toggle_theme(dark)
        app.processEvents()
        win.grab().save(png.replace(".png", "-light.png"))
    report["problems"] = problems
    _say(json.dumps(report, indent=1))
    with open(png.replace(".png", "-report.txt"), "w") as f:
        f.write("\n".join(_OUT) + "\n")
    win.close()
    QCoreApplication.processEvents()
    return 0 if ok and not problems and report["large_devices"] == 270 else 1
