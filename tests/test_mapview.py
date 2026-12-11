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
