"""The map's view (gui/mapview.py): panning room, drawing and dragging."""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QRectF  # noqa: E402
from PySide6.QtWidgets import QApplication, QGraphicsItem  # noqa: E402

APP = QApplication.instance() or QApplication(sys.argv)

from dante_mapper.gui import mapview  # noqa: E402


class PanRoomTest(unittest.TestCase):
    def test_map_stays_in_the_window(self):
        """Panned as far as it goes, a quarter of the window is still on the map: a fast pan
        left the window blank."""
        view = mapview.MapView()
        view.resize(800, 600)
        view.map.setSceneRect(QRectF(0, 0, 400, 300))
        view.make_room()
        for bar in (view.horizontalScrollBar(), view.verticalScrollBar()):
            bar.setValue(bar.minimum())
        shown = view.mapToScene(view.viewport().rect()).boundingRect()
        self.assertGreater(shown.intersected(view.map.sceneRect()).width(), 150)
        for bar in (view.horizontalScrollBar(), view.verticalScrollBar()):
            bar.setValue(bar.maximum())
        shown = view.mapToScene(view.viewport().rect()).boundingRect()
        self.assertGreater(shown.intersected(view.map.sceneRect()).height(), 100)


class DragTest(unittest.TestCase):
    def test_drag_drawn_once_a_frame(self):
        """Many pointer moves while a switch is dragged: drawn once, at the newest one (each
        move drawn, the switch fell behind the pointer)."""
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        view = mapview.MapView()
        drawn = []
        view.map.snap = lambda hub_id, dx, dy: (dx, dy)
        view.map.drag_preview = lambda hub_id, ids, items, dx, dy: drawn.append((dx, dy))

        class Hub:
            id = "sw1"

        class Item:
            hub = Hub()
        view._moving = (Item(), (set(), []), view.mapToScene(0, 0))
        view._press = QPointF(0, 0)
        for x in range(10, 110, 10):
            view.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, QPointF(x, 0),
                                            QPointF(x, 0), Qt.NoButton, Qt.LeftButton,
                                            Qt.NoModifier))
        self.assertEqual(drawn, [])
        self.assertTrue(view._drag_timer.isActive())
        view._drag_timer.stop()
        view._drag_timer.timeout.emit()
        self.assertEqual(len(drawn), 1)
        self.assertAlmostEqual(drawn[0][0], view.mapToScene(100, 0).x() -
                               view.mapToScene(0, 0).x())


def _move(view, x, buttons):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    view.mouseMoveEvent(QMouseEvent(QMouseEvent.MouseMove, QPointF(x, 0), QPointF(x, 0),
                                    Qt.NoButton, buttons, Qt.NoModifier))


class DragFixTest(unittest.TestCase):
    def _view(self):
        from PySide6.QtCore import QPointF
        view = mapview.MapView()
        self.drawn = []
        view.map.snap = lambda hub_id, dx, dy: (dx, dy)
        view.map.drag_preview = lambda hub_id, ids, items, dx, dy: self.drawn.append((dx, dy))

        class Hub:
            id = "sw1"

        class Item:
            hub = Hub()
        view._moving = (Item(), (set(), []), view.mapToScene(0, 0))
        view._press = QPointF(0, 0)
        return view

    def test_lost_release_cancels(self):
        """A move with the button up (the release went elsewhere): the switch is put back
        and the drag ends, instead of following the pointer."""
        from PySide6.QtCore import Qt
        view = self._view()
        ended = []
        view.dragEnded.connect(lambda: ended.append(1))
        _move(view, 50, Qt.LeftButton)
        _move(view, 60, Qt.NoButton)
        self.assertFalse(view.dragging())
        self.assertEqual(self.drawn[-1], (0, 0))
        self.assertEqual(ended, [1])

    def test_stays_a_drag_near_start(self):
        """Dragged away and back near the start: still a drag (it was left moved)."""
        from PySide6.QtCore import Qt
        view = self._view()
        _move(view, 50, Qt.LeftButton)
        _move(view, 3, Qt.LeftButton)
        view._drag_timer.stop()
        view._drag_timer.timeout.emit()
        self.assertAlmostEqual(self.drawn[-1][0], view.mapToScene(3, 0).x() -
                               view.mapToScene(0, 0).x())

    def test_escape_cancels(self):
        """Esc puts the dragged switch back."""
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QKeyEvent
        view = self._view()
        _move(view, 50, Qt.LeftButton)
        view.keyPressEvent(QKeyEvent(QKeyEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        self.assertFalse(view.dragging())
        self.assertEqual(self.drawn[-1], (0, 0))


class GroupTest(unittest.TestCase):
    def test_header_rows_move_with_switch(self):
        """A switch's group header rows move with it when it is dragged."""
        from dante_mapper import demo, topology
        from dante_mapper.gui import theme
        scene = mapview.MapScene()
        scene.show_model(topology.build(demo.raw()), theme.colors(False))
        for hub in scene.layout.hubs:
            _ids, items = scene.group(hub.id)
            for d, _ in hub.devices:
                row = scene.rows.get(d["id"]) or scene.copies.get(d["id"])
                if row is not None:
                    self.assertIn(row, items)


class CacheTest(unittest.TestCase):
    def test_rows_and_switches_cached(self):
        """Devices and switches are drawn once and kept as pictures (panning and dragging
        were slow on a large map)."""
        from dante_mapper import demo, topology
        from dante_mapper.gui import theme
        scene = mapview.MapScene()
        scene.show_model(topology.build(demo.raw()), theme.colors(False))
        items = list(scene.rows.values()) + list(scene.hubs.values())
        self.assertTrue(items)
        for item in items:
            self.assertEqual(item.cacheMode(), QGraphicsItem.DeviceCoordinateCache)


if __name__ == "__main__":
    unittest.main()
