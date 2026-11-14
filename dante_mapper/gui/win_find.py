"""Find (Ctrl/⌘+F). Part of the main window (window.MainWindow)."""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QTableView

from .winbase import device_text, PAGES, PLACEHOLDERS


class FindMixin:
    """Find (Ctrl/⌘+F).
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- find (Ctrl/⌘+F) -------------------------------------------------------------------

    def find(self):
        """Ctrl/⌘+F: move the focus to the search field."""
        self.search_field.setFocus()
        self.search_field.selectAll()

    def _page(self):
        """The name of the page shown."""
        return PAGES[self.tabs.currentIndex()] if hasattr(self, "tabs") else "Network"

    def _page_changed(self, index):
        """A page was shown: the segmented control follows, the search field searches the
        page, and the Details panel is shown as set for the page (on the pages other than
        Network, only if the user added it there)."""
        page = PAGES[index]
        last = getattr(self, "last_page", "Network")
        self.last_page = page
        self.page_now(page)  # (filled when shown: see _refresh_pages)
        if hasattr(self, "details_dock") and page != last:
            if last == "Network":
                self.map_details = self.details_dock.isVisible()
            if page == "Network":
                self.details_dock.setVisible(self.map_details)
            else:
                if self.details_dock.widget() is not self.details and \
                        page in self.details_pages:
                    self.details_dock.setWidget(self.details)
                self.details_dock.setVisible(page in self.details_pages)
                if self.details_popup is not None:
                    self.details_popup.hide()
        if hasattr(self, "page_buttons"):
            self.page_buttons[index].setChecked(True)
            self.search_field.setPlaceholderText(PLACEHOLDERS[PAGES[index]])
            self._search_changed(self.search_field.text())

    def _search_changed(self, text):
        """The search field: on the map (and Switches), it finds devices; in a table, it
        filters the rows."""
        page = PAGES[self.tabs.currentIndex()]
        self.devices_proxy.setFilterFixedString(text if page == "Devices" else "")
        self.routing_view.set_filter(text if page == "Flows" else "")
        self.connections_page.canvas.set_filter(text if page == "Connections" else "")
        self.log_page.set_filter(text if page == "Log" else "")
        self.clock_page.set_filter(text if page == "Clock" else "")
        if page in ("Log", "Clock"):
            self.search_count.setText("")
            return
        if page in ("Devices", "Flows", "Connections"):
            canvas = self.connections_page.canvas
            shown = self.devices_proxy.rowCount() if page == "Devices" else \
                sum(1 for _, ch in self.routing_view.routing.rows if ch is None) \
                if page == "Flows" else len({c.device["id"] for c in canvas.talkers +
                                             canvas.listeners})
            self.search_count.setText("%d shown" % shown if text else "")
            if self.find_matches:
                self.find_matches, self.find_at = [], -1
                self._highlight()
            return
        self._find(text)

    def _click_off_everywhere(self):
        """A click on an empty area (of a table, the grid or Connections) hides the Details
        panel on every page, as on the map."""
        self.connections_page.canvas.backgroundClicked.connect(self._clicked_off)
        self.click_off_views = [self.devices_table, self.routing_view]
        for page in (self.switches_page, self.log_page, self.clock_page):
            self.click_off_views += page.findChildren(QTableView)
        for view in self.click_off_views:
            view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        """Clicks on an empty area of a table, and Enter / Shift+Enter / Esc in the search
        field."""
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton and \
                any(watched is v.viewport() for v in getattr(self, "click_off_views", ())):
            view = next(v for v in self.click_off_views if watched is v.viewport())
            if not view.indexAt(event.position().toPoint()).isValid():
                view.clearSelection()
                self._clicked_off()
        # In the search field: Enter for the next match, Shift+Enter for the previous one, Esc
        # to clear.
        if watched is getattr(self, "search_field", None) and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self._find_step(-1 if event.modifiers() & Qt.ShiftModifier else 1)
                return True
            if event.key() == Qt.Key_Escape:
                self.search_field.clear()
                self.view.setFocus()
                return True
        return super().eventFilter(watched, event)

    def _find(self, text):
        """Find every device on the map that matches `text` (all of its words), in map order,
        and go to the first."""
        words = text.lower().split()
        self.find_matches, self.find_at = [], -1
        if not words or not self.model:
            self.search_count.setText("")
            self._highlight()
            return
        switch_names = {s["id"]: s["name"] for s in self.model["switches"]}
        lay = self.view.map.layout
        order = {h.id: i for i, h in enumerate(lay.hubs)} if lay else {}
        hidden = 0
        for d in self.model["devices"]:
            hay = device_text(d, switch_names)
            if all(w in hay for w in words):
                if d["id"] in self.view.map.rows or d["id"] in self.view.map.hubs:
                    self.find_matches.append(d["id"])
                else:
                    hidden += 1
        if lay:
            self.find_matches.sort(key=lambda i: (order.get(lay.row_hub[i].id, 0), lay.rows[i].y)
                                   if i in lay.rows else (order.get(i, 0), -1))
        if self.find_matches:
            self._find_step(1)
        else:
            self.search_count.setText("No matches" if not hidden else
                                      "%d hidden by Audio Devices Only" % hidden)
            self._highlight()

    def _find_step(self, delta):
        """Go to the next match on the map (`delta` 1) or the previous one (-1)."""
        if not self.find_matches:
            return
        self.find_at = (self.find_at + delta) % len(self.find_matches)
        self.search_count.setText("%d of %d" % (self.find_at + 1, len(self.find_matches)))
        # On the Switches page, find without leaving the page; elsewhere, on the map. (By name:
        # the pages' order has changed before.)
        if self.tabs.currentIndex() != PAGES.index("Switches"):
            self.tabs.setCurrentWidget(self.view)
        self.select("device", self.find_matches[self.find_at], center=True)
