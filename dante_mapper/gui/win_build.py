"""The main window's widgets, actions, menus and toolbar. Part of the main window
(window.MainWindow)."""

import json
import sys

from PySide6.QtCore import QSize, QSortFilterProxyModel, Qt, QTimer, QUrl
from PySide6.QtGui import (QAction, QActionGroup, QDesktopServices, QIcon, QKeySequence,
                           QStandardItemModel)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QComboBox,
                               QDockWidget, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMenu, QMenuBar, QProgressBar, QSizePolicy, QTableView, QTabWidget,
                               QToolBar, QToolButton, QWidget)

from .. import eventlog, exports, pinger, topology, wan

from . import (clockpage, connections, icons, logpage, mapview, routing, sidebar, switches,
               tablefit, theme)
from .winbase import (COLUMN_CAPS, DetailsPanel, DockTitle, dot_icon, EXPORT_TITLES, HELP_URL,
                      MAX_COLUMN, PAGES, RENAMED_PAGES, SORT_ROLE, TABLE_PAGES, VIEWS)


class BuildMixin:
    """The main window's widgets, actions, menus and toolbar.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- building the window ------------------------------------------------------------

    def _build(self):
        """Build the window's widgets: the pages, the sidebar and the Details panel, the menus
        and toolbar (through _actions) and the status bar."""
        self.colors = theme.colors(self.dark)

        # -- Network: the map --
        self.view = mapview.MapView()
        self.view.deviceClicked.connect(lambda i: self.select("device", i))
        self.view.hubClicked.connect(lambda i: self.select("hub", i))
        self.view.backgroundClicked.connect(self._clicked_off)
        self.view.deviceMenu.connect(self._device_menu)
        self.view.hubMenu.connect(self._hub_menu)
        self.view.backgroundMenu.connect(self._background_menu)
        self.view.deviceDropped.connect(self._device_dropped)
        self.view.hubMoved.connect(self._hub_moved)
        self.view.reshaped.connect(self._redraw)  # the window changed shape: fill it again
        # Primary | Secondary | Both: the network that the map shows, when there is a secondary.
        self.net_switch = QFrame(self.view)
        row = QHBoxLayout(self.net_switch)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.net_buttons = {}
        group = QButtonGroup(self.net_switch)
        self.network_view = self.settings.value("network_view", "primary")
        for key, text, tip in (("primary", "Primary", "Primary network"),
                               ("secondary", "Secondary", "Secondary (redundant) network"),
                               ("both", "Both", "Both networks, each device shown once")):
            button = QToolButton()
            button.setText(text)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setObjectName({"primary": "first", "both": "last"}.get(key, "middle"))
            button.setChecked(key == self.network_view)
            button.clicked.connect(lambda _=False, k=key: self.show_network(k))
            group.addButton(button)
            row.addWidget(button)
            self.net_buttons[key] = button
        self.view.set_overlay_left(self.net_switch)
        self.find_matches, self.find_at = [], -1  # Find: the devices found, and the current one

        # -- Devices: a table, sorted and filtered through a proxy --
        self.devices_model = QStandardItemModel()
        self.devices_proxy = QSortFilterProxyModel()
        self.devices_proxy.setSourceModel(self.devices_model)
        self.devices_proxy.setSortRole(SORT_ROLE)
        self.devices_proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.devices_proxy.setFilterKeyColumn(-1)
        self.devices_table = self._table(self.devices_proxy)
        # A long model or type must not push the other columns away.
        self.devices_table.fitter.caps = lambda column: COLUMN_CAPS.get(
            self.devices_model.headerData(column, Qt.Horizontal), MAX_COLUMN)
        self.devices_table.clicked.connect(self._device_row_clicked)
        self.devices_table.doubleClicked.connect(self._device_row_double_clicked)
        self.devices_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.devices_table.customContextMenuRequested.connect(
            lambda pos: self._device_menu(
                self.devices_table.indexAt(pos).data(Qt.UserRole),
                self.devices_table.viewport().mapToGlobal(pos)))

        # Flows: the routing grid (transmitters across the top, receivers down the side).
        self.routing_view = routing.RoutingView()
        self.routing_view.clicked.connect(self._routing_clicked)
        self.routing_view.deviceDoubleClicked.connect(self._routing_device_opened)

        # Connections: talkers left, listeners right, a line for each connection.
        self.connections_page = connections.ConnectionsPage()
        canvas = self.connections_page.canvas
        canvas.deviceClicked.connect(lambda i: self.select("device", i))
        canvas.flowClicked.connect(self._connection_clicked)
        canvas.routeRequested.connect(self.route)

        # Clock: PTP leaders, gPTP grandmasters, who follows them, sample rates, lock.
        self.clock_page = clockpage.ClockPage(self._table)
        self.clock_page.deviceActivated.connect(lambda i: self.select("device", i))

        # Config: the selected switch's ports and VLANs, or another device's configuration.
        self.switches_page = switches.SwitchesPage(self._table)
        self.switches_page.deviceMenu.connect(self._device_menu)
        self.switches_page.settings_panel = self._config_settings_panel  # (Dante devices)
        self.switches_page.deviceActivated.connect(
            lambda i: (self.tabs.setCurrentWidget(self.view), self.select("device", i, True)))

        # Log: errors and events, scan to scan.
        self.log_page = logpage.LogPage(self._save_log_csv)
        if self.card_not_found:  # (after the window is built, so the Log keeps it)
            QTimer.singleShot(0, lambda: self.log_page.add([eventlog.entry(
                "warning", "Scan", "%s: not connected, scanning every card" %
                topology.card_label(self.card_not_found).capitalize())]))
        self.log_page.activated.connect(self._log_clicked)
        self.log_page.cleared.connect(self._log_cleared)
        try:  # the last session's Log, if the Log is kept between sessions
            saved = json.loads(self.settings.value("event_log", "[]") or "[]") \
                if self.prefs["keep_log"] else []
        except ValueError:
            saved = []
        self.log_page.set_entries(saved if isinstance(saved, list) else [])
        self.log_last = None  # the map that the Log last compared with
        self.scanner_seen = set()  # the scanner's warnings logged this session
        self.log_rescan = False

        # The pages; the toolbar's segmented control switches between them (there is no tab
        # bar).
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().hide()
        self.tabs.currentChanged.connect(self._page_changed)
        self.tabs.addTab(self.view, "Network")
        self.tabs.addTab(self.devices_table, "Devices")
        self.tabs.addTab(routing.RoutingPage(self.routing_view), "Flows")
        self.tabs.addTab(self.connections_page, "Connections")
        self.tabs.addTab(self.clock_page, "Clock")
        self.tabs.addTab(self.switches_page, "Config")
        self.tabs.addTab(self.log_page, "Log")
        self.setCentralWidget(self.tabs)

        # The sidebar (left): problems, groups, devices and switches, to get around.
        self.sidebar = sidebar.Sidebar(dot_icon)
        self.sidebar.issueActivated.connect(self._issue_clicked)
        self.sidebar.deviceActivated.connect(
            lambda i: (self.tabs.setCurrentWidget(self.view), self.select("device", i, True)))
        self.sidebar.switchActivated.connect(self.show_switch)
        self.sidebar.groupChosen.connect(self.use_group)
        self.sidebar.openErrors.connect(self.show_errors)
        self.sidebar.errorsInLog.connect(self.errors_in_log)
        self.sidebar.dismissOffline.connect(self.dismiss_offline)
        self.errors_window = None
        # Windows of their own (Settings, Device Settings, Errors, Network Tools, …): not
        # inside the main window, so they move on their own and can go behind it. Kept here so
        # that they stay open, and closed with the main window.
        self.side_windows = []
        self.settings_window = None
        self.sidebar.groupMenu.connect(self._group_menu)
        self.sidebar.deviceMenu.connect(self._device_menu)
        self.group = None  # the quick-select group shown, or None for every device
        self._group_now = set()  # its devices' ids on this map
        dock = QDockWidget("Sidebar", self)
        dock.setObjectName("status")  # its name in saved layouts and workspaces
        dock.setTitleBarWidget(QWidget())  # a source list needs no heading
        dock.setWidget(self.sidebar)
        dock.setFeatures(QDockWidget.DockWidgetClosable)  # not floatable, so it cannot be lost
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.status_dock = dock

        self.details = DetailsPanel()
        self.details.flashClicked.connect(self.flash)
        self.details.linkClicked.connect(self._link_clicked)
        dock = QDockWidget("Details", self)
        dock.setObjectName("details")
        dock.setTitleBarWidget(DockTitle(dock))
        dock.setWidget(self.details)
        dock.setFeatures(QDockWidget.DockWidgetClosable)  # not floatable, so it cannot be lost
        self.addDockWidget(Qt.RightDockWidgetArea, dock)
        self.details_dock = dock
        self.details_user_hidden = False  # the user closed the panel (View → Details, Map Only)
        # The pages other than Network show the panel only if the user added it there.
        added = self.settings.value("detailsPages") or []
        self.details_pages = {RENAMED_PAGES.get(p, p) for p in
                              ({added} if isinstance(added, str) else set(added))}
        self.map_details = True  # the panel was shown when the Network page was left
        self.details_popup = None
        self.resizeDocks([self.status_dock, self.details_dock], [260, 340], Qt.Horizontal)

        # -- menus and toolbar --
        self._actions()
        self.details.flash.setToolTip("Flash Front Panel (%s)" % self.act_flash.shortcut()
                                      .toString(QKeySequence.NativeText))

        # -- the status bar --
        self.mode_label = QLabel()
        self.scan_label = QLabel()
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)  # indeterminate: it only shows that a scan is in progress
        self.busy.setMaximumWidth(120)
        self.busy.setMaximumHeight(12)
        self.busy.hide()
        # Bottom left: the network card that the scan uses (select another to scan that one;
        # … opens Settings), then the connection.
        self.conn_dot = QLabel()
        # (its tooltip states what the light currently means: see _show_connection)
        self.conn_label = QLabel()
        self.iface_box = QComboBox()
        self.iface_box.setToolTip("Network card to scan")
        self.iface_box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.iface_box.activated.connect(self._interface_picked)
        more = QToolButton()
        more.setText("…")
        more.setToolTip(self.act_settings.toolTip())
        more.setAutoRaise(True)
        more.clicked.connect(self.edit_settings)
        self.statusBar().addWidget(QLabel(" Network card:"))
        self.statusBar().addWidget(self.iface_box)
        self.statusBar().addWidget(more)
        self.statusBar().addWidget(QLabel("  "))
        self.statusBar().addWidget(self.conn_dot)
        self.statusBar().addWidget(self.conn_label)
        self.statusBar().addWidget(self.mode_label)
        self.mode_label.setStyleSheet("color: gray; padding-left: 8px")
        self.statusBar().addPermanentWidget(self.scan_label)
        self.interfaces = []
        # Each time the app opens, the network card is chosen before anything is scanned
        # (choose_card): until then, rescan() asks for it instead of scanning.
        self.card_chosen = False
        self.card_dialog = None
        self.scanning = False
        self.engine_error = None
        self.interfacesFound.connect(self._take_interfaces)
        self._refresh_interfaces()
        self.iface_timer = QTimer(self)  # detects a cable unplugged, a Wi-Fi network joined, …
        self.iface_timer.timeout.connect(self._refresh_interfaces)
        self.iface_timer.start(10000)
        self.statusBar().addPermanentWidget(self.busy)
        self.apply_theme()

    def _table(self, model):
        """A read-only, sortable table showing `model`, one row selected at a time, in the
        window's style. Returns the QTableView."""
        table = QTableView()
        table.setModel(model)
        table.setSortingEnabled(True)
        table.sortByColumn(0, Qt.AscendingOrder)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(24)
        table.setShowGrid(False)
        table.setWordWrap(False)
        tablefit.fit(table)
        return table

    @staticmethod
    def _no_role_guess(menu):
        """A menu's (or the menu bar's) items keep their place on a Mac (see _actions): no
        role from their names."""
        for action in menu.actions():
            if action.menuRole() == QAction.TextHeuristicRole:
                action.setMenuRole(QAction.NoRole)

    def _menu_shown(self):
        """A menu opens: the items added to it since (Recent, Workspaces, …) get no role."""
        menu = self.sender()
        if isinstance(menu, QMenu):
            self._no_role_guess(menu)

    def _action(self, text, slot, shortcut=None, checkable=False, checked=False):
        """A menu and toolbar action that calls `slot` (with the new state, if `checkable`).
        Returns the QAction (its tooltip, its name and shortcut, is set by _key_tips)."""
        action = QAction(text, self)
        # On a Mac, Qt places an item when it is added to a menu, by its role: none from its
        # name (Settings, About and Quit set theirs). See _no_role_guess.
        action.setMenuRole(QAction.NoRole)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        if checkable:
            action.setCheckable(True)
            action.setChecked(checked)
            action.toggled.connect(slot)
        else:
            action.triggered.connect(slot)
        return action

    @staticmethod
    def _key_tip(action):
        """An action's tooltip: its name, and its shortcut in parentheses if it has one, as
        this platform writes it ("Rescan (⌘R)" on a Mac, "Rescan (F5)" elsewhere)."""
        name = action.text().replace("&", "").rstrip("…")
        keys = action.shortcut().toString(QKeySequence.NativeText)
        return "%s (%s)" % (name, keys) if keys else name

    def _key_tips(self):
        """Give each of the window's own actions (not the pages') its name-and-shortcut
        tooltip (see _key_tip)."""
        own = self.findChildren(QAction, options=Qt.FindDirectChildrenOnly)
        for action in own + [self.act_sidebar, self.details_dock.toggleViewAction()]:
            if action.text():
                action.setToolTip(self._key_tip(action))

    def _actions(self):
        """Create every action, then the menu bar and the toolbar that show them."""
        a = self._action

        # -- the toolbar's actions, and File's --
        self.act_rescan = a("Rescan", self.manual_rescan, QKeySequence.Refresh)
        # The sidebar, shown and hidden as in Finder and Mail (⌃⌘S on a Mac).
        self.act_sidebar = self.status_dock.toggleViewAction()
        self.act_sidebar.setText("Sidebar")
        self.act_sidebar.setShortcut(QKeySequence("Meta+Ctrl+S" if sys.platform == "darwin"
                                                  else "Ctrl+Alt+S"))
        self.act_settings = a("Settings…", lambda: self.edit_settings(), "Ctrl+,")
        self.act_open = a("Open Map…", self.open_map, QKeySequence.Open)
        self.act_save = a("Save Map…", self.save_map, QKeySequence.Save)
        self.act_export = a("Picture of the Map…", self.export_picture, "Ctrl+E")
        self.act_export_all = a("Everything (Excel Workbook)…", lambda: self.export_table(None),
                                "Ctrl+Shift+X")
        self.act_export_report = a("Network Report (PDF)…", self.export_report)
        self.export_actions = {name: a(EXPORT_TITLES[name], lambda _=False, n=name:
                                       self.export_table(n)) for name in exports.TABLES}

        # -- offline designs and routing files --
        self.act_offline = a("Work Offline", self.set_offline, "Ctrl+Shift+O", checkable=True)
        self.act_new_design = a("New Offline Design", self.new_design, "Ctrl+Shift+N")
        self.act_add_virtual = a("Add Virtual Device…", lambda: self.add_virtual(),
                                 "Ctrl+Shift+D")
        self.act_save_routing = a("Save Routing…", self.save_routing, "Ctrl+Shift+R")
        self.act_load_routing = a("Load Routing…", self.load_routing, "Ctrl+Shift+L")
        self.act_quit = a("Quit", self.close, QKeySequence.Quit)
        self.act_quit.setMenuRole(QAction.QuitRole)

        # -- the map: zoom, find, and what it shows --
        self.act_fit = a("Zoom to Fit", self.view.fit, "Ctrl+0")
        # Switches dragged on the map: {switch id: [dx, dy]}, kept until reset.
        # (A lambda: the menu passes its checked state, which reset_moved would take for an id.)
        self.act_reset_moved = a("Reset Switch Positions", lambda: self.reset_moved())
        self.act_find = a("Find Device…", self.find, QKeySequence.Find)
        self.act_zoom_in = a("Zoom In", lambda: self.view.zoom(1.25), QKeySequence.ZoomIn)
        self.act_zoom_out = a("Zoom Out", lambda: self.view.zoom(0.8), QKeySequence.ZoomOut)
        # PA View: the map laid out as a PA seen from FOH, in the AV color code
        # (switches' cable tape and side tags; amplifiers' cable colors and fanout labels).
        self.act_pa = a("PA View", lambda on: self.set_view("pa" if on else "audio"),
                        "Ctrl+Shift+P", checkable=True,
                        checked=self.settings.value("pa_view", False, type=bool))
        # The view: Network View (the ordinary map), PA View or Comms View (intercom devices).
        self.view_mode = self.settings.value("view_mode", "") or \
            ("pa" if self.act_pa.isChecked() else "audio")
        if self.view_mode not in VIEWS:
            self.view_mode = "audio"
        self.act_pa.setChecked(self.view_mode == "pa")
        self.view_group = QActionGroup(self)
        self.view_actions = {}
        for key, (title, tip) in VIEWS.items():
            act = QAction(title, self, checkable=True)
            act.setMenuRole(QAction.NoRole)
            act.setToolTip(tip)
            act.setChecked(key == self.view_mode)
            act.triggered.connect(lambda _=False, k=key: self.set_view(k))
            self.view_group.addAction(act)
            self.view_actions[key] = act
        self.act_comms = self.view_actions["comms"]
        self.act_comms.setShortcut("Ctrl+Shift+C")
        # Use Company Profile: the imported profile on or off, kept loaded (with its key).
        self.act_use_profile = a("Use Company Profile", self._use_profile_toggled,
                                 checkable=True,
                                 checked=self.settings.value("use_naming_profile", True,
                                                             type=bool))
        self.act_import_profile = a("Import Company Profile…", self.import_profile)
        self.act_remove_profile = a("Remove Company Profile", self.remove_profile)
        self.act_profile_manager = a("Company Profile Manager…", self.open_profile_manager)
        self.profile_manager = None
        self.load_naming_profile()
        # Audio Devices Only hides computers, printers, phones and the like (not network
        # equipment).
        self.act_audio = a("Audio Devices Only", self._audio_only, "Ctrl+Shift+A", checkable=True,
                           checked=self.settings.value("audio_only", False, type=bool))
        # Devices that could not be named (only an address or MAC): hidden while this is on.
        self.act_unresolved = a("Hide Unresolved Devices", self._audio_only, "Ctrl+Shift+U",
                                checkable=True,
                                checked=self.settings.value("hide_unresolved", False, type=bool))
        # Every device on the map by its IP address instead of its name (its MAC without one).
        self.act_addresses = a("Show IP Addresses", self._show_addresses, checkable=True,
                               checked=self.settings.value("show_addresses", False, type=bool))
        # Show IP Addresses: in the map's button group at the top right, before the zoom
        # buttons, with a divider between them.
        unresolved = QToolButton(self.view.buttons)
        unresolved.setDefaultAction(self.act_addresses)
        unresolved.setAutoRaise(True)
        unresolved.setFocusPolicy(Qt.NoFocus)
        unresolved.setFixedSize(26, 22)
        unresolved.setIconSize(QSize(16, 16))
        unresolved.setToolTip("Show IP Addresses: each device by its address instead of its "
                              "name")
        divider = QFrame(self.view.buttons)
        divider.setObjectName("zoomDivider")
        divider.setFixedSize(1, 16)
        zoom_row = self.view.buttons.layout()
        zoom_row.insertWidget(0, unresolved)
        zoom_row.insertSpacing(1, 3)
        zoom_row.insertWidget(2, divider, 0, Qt.AlignVCenter)
        zoom_row.insertSpacing(3, 3)
        self.view.place_overlays()
        # ISP / WAN (Settings → Map): a node connected to the router, with the public address,
        # the provider and the latency. It is in no menu or toolbar (Settings holds it), but
        # ⇧⌘I still toggles it.
        self.act_internet = a("ISP / WAN", self._internet_toggled, "Ctrl+Shift+I",
                              checkable=True,
                              checked=self.settings.value("show_internet", False, type=bool))
        self.wan = wan.WanWatch()
        self.wan_shown = None  # the ISP node's (title, subtitle), as drawn
        # Link Labels: the ports and speed on the links between switches.
        self.act_labels = a("Link Labels", self._redraw, checkable=True,
                            checked=self.settings.value("show_link_labels", False, type=bool))

        # Map Overlays (Map menu): each independent, each remembered.
        def overlay(text, key, default):
            """A checkable Map Overlays action, remembered under `key` in the settings."""
            return a(text, self._overlays_changed, checkable=True,
                     checked=self.settings.value(key, default, type=bool))

        # Each device's switch port on its row (amber when slower than 1 Gb/s, red with input
        # errors); when off, the port is still shown on hover and in the Details panel.
        self.act_ports = overlay("Switch Ports", "overlay_ports", False)
        # Each device's VLAN tag (in its VLAN's color) and CTL for a control VLAN.
        self.act_vlans = overlay("VLANs", "overlay_vlans", True)
        # Traffic and link load from the switches' counters: links amber past half full,
        # red past 80%.
        self.act_traffic = overlay("Traffic (Up / Down)", "overlay_traffic", True)
        self.act_load = overlay("Link Load Colors", "overlay_load", True)
        # Cable lengths from the switches' cable tests (Beta).
        self.act_cable = overlay("Cable Lengths", "overlay_cable", True)
        # One small ping per device every 10 s, while the overlay is on.
        self.act_ping = overlay("Ping Times", "overlay_ping", False)

        # -- Network Tools (a menu of their own, and in the context menus) --
        self.path = None  # Trace Path: its hops, highlighted on the map
        self.tools_window = None
        self.act_tool_ping = a("Ping…", lambda: self.tool("ping"), "Ctrl+Shift+P")
        self.act_traceroute = a("Traceroute…", lambda: self.tool("traceroute"))
        self.act_lookup = a("Look Up Name…", lambda: self.tool("lookup"))
        self.act_trace_path = a("Trace Path To…", lambda: self.trace_path(), "Ctrl+Shift+T")
        self.act_clear_path = a("Clear Path", self.clear_path)
        self.act_clear_path.setEnabled(False)
        self.act_tools_window = a("Show Results", lambda: self._tools_window().show_now())
        self.rates = {}  # switch id -> {port: [in, out]}: the latest traffic
        self.pinger = pinger.Pinger()
        self.pings = {}  # device id -> (text, level): the latest ping times

        # -- appearance, the selected device, and the other windows --
        self.act_dark = a("Dark Theme", self._toggle_theme, checkable=True, checked=self.dark)
        # Vibrant Colors: routers, switches and access points in their full color.
        self.act_vibrant = a("Vibrant Colors", self.set_vibrant, checkable=True,
                             checked=self.vibrant)
        self.act_flash = a("Flash Front Panel", self.flash, "Ctrl+I")
        self.act_flash.setEnabled(False)  # until a device that can flash is selected
        self.act_rename = a("Rename Device…", self.rename, "F2")
        self.act_rename.setEnabled(False)
        self.act_log = a("Scan Log", self.show_log)
        self.act_bridge = a("Dante ↔ Milan Bridge (Beta)…", self.show_bridge)
        self.bridge_window = None
        self.act_errors = a("Errors Window", self.show_errors, "Ctrl+Shift+E")
        self.act_clear_log = a("Clear Log", lambda: self.log_page.clear())
        self.act_about = a("About Network Mapper", self.about)
        self.act_log_file = a("Show Log File", self.show_log_file)
        self.act_about.setMenuRole(QAction.AboutRole)

        # More actions, for a complete menu bar (on a Mac, the app menu receives About,
        # Settings and Quit by their roles, and Hide, Hide Others and Services from the system).
        self.act_settings.setMenuRole(QAction.PreferencesRole)
        self.act_rescan.setShortcuts([QKeySequence.Refresh, QKeySequence("Ctrl+R")])
        self.act_close = a("Close Window", self.close, QKeySequence.Close)
        self.act_save.setText("Save Map")
        self.act_save_as = a("Save Map As…", lambda: self.save_map(ask=True),
                             QKeySequence.SaveAs)
        self.act_find_next = a("Find Next", lambda: self._find_again(1), QKeySequence.FindNext)
        self.act_find_prev = a("Find Previous", lambda: self._find_again(-1),
                               QKeySequence.FindPrevious)
        # Edit commands go to the widget that has keyboard focus (see _edit).
        self.act_undo = a("Undo", lambda: self._edit("undo"), QKeySequence.Undo)
        self.act_redo = a("Redo", lambda: self._edit("redo"), QKeySequence.Redo)
        self.act_cut = a("Cut", lambda: self._edit("cut"), QKeySequence.Cut)
        self.act_copy = a("Copy", lambda: self._edit("copy"), QKeySequence.Copy)
        self.act_paste = a("Paste", lambda: self._edit("paste"), QKeySequence.Paste)
        self.act_select_all = a("Select All", lambda: self._edit("selectAll"),
                                QKeySequence.SelectAll)
        self.act_full = a("Enter Full Screen", self._toggle_full_screen,
                          QKeySequence.FullScreen)
        self.act_minimize = a("Minimize", self.showMinimized, "Ctrl+M")
        self.act_zoom_window = a("Zoom", self._zoom_window)
        self.act_front = a("Bring All to Front", lambda: (self.showNormal() if
                                                          self.isMinimized() else None,
                                                          self.raise_(), self.activateWindow()))
        self.act_help = a("Network Mapper Help",
                          lambda: QDesktopServices.openUrl(QUrl(HELP_URL)),
                          QKeySequence.HelpContents)
        self.act_keys = a("Keyboard Shortcuts", self.show_shortcuts)
        self.act_report = a("Report a Bug…", self.report_bug)

        # -- the menu bar --
        # On a Mac, one menu bar for every window of the app (Settings, Device Settings, …
        # are windows of their own): a menu bar without a parent, as Qt documents. Elsewhere,
        # the main window's own.
        if sys.platform == "darwin":
            self.shared_menu_bar = QMenuBar(None)
            bar = self.shared_menu_bar
        else:
            bar = self.menuBar()
        # File
        m = bar.addMenu("&File")
        m.addAction(self.act_new_design)
        m.addAction(self.act_open)
        self.recent_menu = m.addMenu("Open Recent")  # filled as it opens
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        m.addSeparator()
        m.addAction(self.act_close)
        m.addAction(self.act_save)
        m.addAction(self.act_save_as)
        m.addSeparator()
        m.addAction(self.act_save_routing)
        m.addAction(self.act_load_routing)
        m.addSeparator()
        m.addAction(self.act_import_profile)
        m.addAction(self.act_remove_profile)
        m.addAction(self.act_use_profile)
        m.addAction(self.act_profile_manager)
        m.addSeparator()
        export = m.addMenu("Export")
        for name in exports.TABLES:
            export.addAction(self.export_actions[name])
        export.addSeparator()
        export.addAction(self.act_export_report)
        export.addAction(self.act_export_all)
        export.addSeparator()
        export.addAction("Log…", lambda: self.log_page.export()).setMenuRole(QAction.NoRole)
        export.addAction(self.act_export)
        m.addSeparator()
        m.addAction(self.act_quit)
        # Edit
        m = bar.addMenu("&Edit")
        for act in (self.act_undo, self.act_redo):
            m.addAction(act)
        m.addSeparator()
        for act in (self.act_cut, self.act_copy, self.act_paste, self.act_select_all):
            m.addAction(act)
        m.addSeparator()
        find = m.addMenu("Find")
        for act in (self.act_find, self.act_find_next, self.act_find_prev):
            find.addAction(act)
        m.addSeparator()
        m.addAction(self.act_rename)
        m.addAction(self.act_add_virtual)
        m.addAction(self.act_clear_log)
        # Scan (on a Mac, also the one-time Milan / AVB setup)
        m = bar.addMenu("&Scan")
        m.addAction(self.act_rescan)
        m.addAction(self.act_offline)
        m.addAction(self.act_settings)
        m.addSeparator()
        m.addAction(self.act_flash)
        m.addAction(self.act_log)
        if sys.platform == "darwin":
            m.addSeparator()
            self.act_avb_setup = m.addAction("Set Up Milan / AVB Access…", self.setup_avb)
            self.act_avb_remove = m.addAction("Remove Milan / AVB Access…", self.remove_avb)
            for act in (self.act_avb_setup, self.act_avb_remove):
                act.setMenuRole(QAction.NoRole)  # (see _action)
            m.aboutToShow.connect(self._avb_menu)
        # Network Tools
        m = bar.addMenu("Network &Tools")
        for act in (self.act_tool_ping, self.act_traceroute, self.act_lookup):
            m.addAction(act)
        m.addSeparator()
        m.addAction(self.act_trace_path)
        m.addAction(self.act_clear_path)
        m.addSeparator()
        m.addAction(self.act_tools_window)
        # View: the pages, the panels and windows.
        m = bar.addMenu("&View")
        self.tab_actions = []
        for i, name in enumerate(PAGES):
            act = a(name, lambda _=False, i=i: self.tabs.setCurrentIndex(i), "Ctrl+%d" % (i + 1))
            m.addAction(act)
            self.tab_actions.append(act)
        m.addSeparator()
        self.panels_menu = m
        m.addAction(self.act_sidebar)
        m.addAction(self.details_dock.toggleViewAction())
        self.details_dock.toggleViewAction().triggered.connect(self._details_by_user)
        self.toolbar_slot = m.addSeparator()  # Show Toolbar goes before it, once it exists
        m.addAction(self.act_errors)
        m.addAction(self.act_bridge)
        if sys.platform == "darwin":
            self.addAction(self.act_full)  # macOS adds its own Enter Full Screen to View
        else:
            m.addSeparator()
            m.addAction(self.act_full)
        # Map: the view, the network shown, what the map shows, overlays and zoom.
        m = bar.addMenu("&Map")
        for act in self.view_actions.values():  # Network View, PA View, Comms View: one at a time
            m.addAction(act)
        self.addAction(self.act_pa)  # (its shortcut switches between PA View and Network View)
        m.addSeparator()
        # The network shown: one at a time, like radio buttons.
        self.net_actions = {}
        networks = QActionGroup(self)
        for key, text in (("primary", "Primary Network"), ("secondary", "Secondary Network"),
                          ("both", "Both Networks")):
            # Only the action turned on acts: the others turning off must not call back.
            act = a(text, lambda on, k=key: on and self.show_network(k), checkable=True,
                    checked=key == self.settings.value("network_view", "primary"))
            networks.addAction(act)
            m.addAction(act)
            self.net_actions[key] = act
        m.addSeparator()
        m.addAction(self.act_audio)  # (ISP / WAN is in Settings → Map)
        m.addAction(self.act_unresolved)
        m.addAction(self.act_addresses)
        overlays = m.addMenu("Map Overlays")
        for act in (self.act_ports, self.act_vlans, self.act_traffic, self.act_load, self.act_ping,
                    self.act_cable, self.act_labels):
            overlays.addAction(act)
        m.addSeparator()
        for act in (self.act_zoom_in, self.act_zoom_out, self.act_fit, self.act_reset_moved):
            m.addAction(act)
        # Dark Theme and Vibrant Colors are in Settings → Appearance (set once, not during a
        # show). Toolbar icons belong on the toolbar, not in the menu.
        for act in (self.act_audio, self.act_pa, self.act_sidebar, self.act_unresolved,
                    self.act_addresses):
            act.setIconVisibleInMenu(False)
        self.addAction(self.act_internet)  # its shortcut works without a menu item
        # Workspaces: a menu of their own, between Map and Window (filled when it opens).
        self.workspace_menu = bar.addMenu("Wor&kspace")
        self.workspace_menu.aboutToShow.connect(self._fill_workspaces)
        self._fill_workspaces()
        # Window
        m = bar.addMenu("&Window")
        for act in (self.act_minimize, self.act_zoom_window):
            m.addAction(act)
        m.addSeparator()
        m.addAction(self.act_front)
        # Help
        m = bar.addMenu("&Help")
        m.addAction(self.act_help)
        m.addAction(self.act_keys)
        m.addAction(self.act_report)
        m.addAction(self.act_log_file)
        m.addSeparator()
        m.addAction(self.act_about)
        self._key_tips()  # every action's tooltip: its name and shortcut
        # On a Mac, Qt moves an item whose name starts with "Config", "Settings", "Options",
        # … to the application menu as Preferences, in place of Settings: only Settings, About
        # and Quit go there (their own roles); every other item stays where it is put.
        self._no_role_guess(bar)  # (the menus' own titles)
        for menu in bar.findChildren(QMenu):
            self._no_role_guess(menu)
            menu.aboutToShow.connect(self._menu_shown)

        # -- the toolbar --
        # Laid out like a Mac app's toolbar (and in the title bar on a Mac): actions at the left,
        # the pages as a segmented control in the middle, search at the right. Settings, labels
        # and zoom are in the menus (and zoom also on the map).
        tb = QToolBar("Toolbar")
        tb.setObjectName("toolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        big = QApplication.font()
        big.setPointSizeF(max(big.pointSizeF() * 1.1, 13))  # easy to read at a glance
        # Three columns: icon buttons at the left (like Dante Controller's), the pages in the
        # middle of the window, search at the right. The two sides are kept at the same width,
        # so that the pages are centered in the window.
        bar = QWidget()
        bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        grid = QGridLayout(bar)
        grid.setContentsMargins(6, 4, 6, 4)
        grid.setHorizontalSpacing(12)
        # Left: icon buttons, each showing its action (and its tooltip); None is a space.
        self.tool_left = QWidget()
        row = QHBoxLayout(self.tool_left)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.tool_buttons = []
        for act in (self.act_sidebar, None, self.act_settings, self.act_rescan, None,
                    "views", None, self.act_audio, self.act_flash):
            if act is None:
                row.addSpacing(10)
                continue
            if act == "views":  # the view, as a pop-up menu
                self.view_box = QComboBox()
                self.view_box.setToolTip("View: the ordinary map, PA View or Comms View")
                self.view_box.setFocusPolicy(Qt.NoFocus)
                for key, (title, tip) in VIEWS.items():
                    self.view_box.addItem(title, key)
                    self.view_box.setItemData(self.view_box.count() - 1, tip, Qt.ToolTipRole)
                # Wide enough for its longest view's name (the toolbar must not squeeze it).
                self.view_box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
                self.view_box.setMinimumContentsLength(max(len(t) for t, _ in VIEWS.values()))
                self.view_box.setCurrentIndex(self.view_box.findData(self.view_mode))
                self.view_box.activated.connect(
                    lambda i: self.set_view(self.view_box.itemData(i)))
                row.addWidget(self.view_box)
                continue
            button = QToolButton()
            button.setDefaultAction(act)
            button.setToolButtonStyle(Qt.ToolButtonIconOnly)
            button.setIconSize(QSize(22, 22))
            button.setFixedSize(36, 32)
            button.setFocusPolicy(Qt.NoFocus)
            button.setObjectName("tool")
            row.addWidget(button)
            self.tool_buttons.append(button)
        row.addStretch(1)
        # Middle: the pages, as a segmented control (first / middle / last for rounded ends).
        self.pages = QWidget()
        self.pages.setObjectName("pages")
        row = QHBoxLayout(self.pages)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.page_group = QButtonGroup(self.pages)
        self.page_buttons = []
        for i, name in enumerate(PAGES):
            button = QToolButton()
            button.setText(name)
            button.setFont(big)
            button.setCheckable(True)
            button.setChecked(i == 0)
            button.setFocusPolicy(Qt.NoFocus)
            button.setToolTip(self._key_tip(self.tab_actions[i]))  # "Devices (⌘2)"
            button.setObjectName(("first" if i == 0 else "last" if i == len(PAGES) - 1
                                  else "middle"))
            self.page_group.addButton(button, i)
            row.addWidget(button)
            self.page_buttons.append(button)
        self.page_group.idClicked.connect(self.tabs.setCurrentIndex)
        # Right: the number of matches or rows shown, and the search field.
        self.tool_right = QWidget()
        row = QHBoxLayout(self.tool_right)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addStretch(1)
        self.search_count = QLabel()
        self.search_count.setObjectName("searchCount")
        row.addWidget(self.search_count)
        self.search_field = QLineEdit()
        self.search_field.setObjectName("search")
        self.search_field.setFont(big)
        self.search_field.setClearButtonEnabled(True)
        self.search_field.setFixedWidth(240)
        self.search_field.setToolTip("Find (%s)" % self.act_find.shortcut().toString(
            QKeySequence.NativeText))
        self.search_field.textChanged.connect(self._search_changed)
        self.search_field.installEventFilter(self)  # Enter, Shift+Enter and Esc: eventFilter
        self.search_icon = self.search_field.addAction(QIcon(), QLineEdit.LeadingPosition)
        row.addWidget(self.search_field)
        grid.addWidget(self.tool_left, 0, 0)
        grid.addWidget(self.pages, 0, 1, Qt.AlignCenter)
        grid.addWidget(self.tool_right, 0, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        side = max(self.tool_left.sizeHint().width(), self.tool_right.sizeHint().width())
        self.tool_left.setMinimumWidth(side)
        self.tool_right.setMinimumWidth(side)
        tb.addWidget(bar)
        self.addToolBar(Qt.TopToolBarArea, tb)
        self.toolbar = tb
        self.setUnifiedTitleAndToolBarOnMac(True)
        self._page_changed(0)
        show = tb.toggleViewAction()
        show.setText("Show Toolbar")
        self.panels_menu.insertAction(self.toolbar_slot, show)

    def apply_theme(self):
        """Apply the current theme (dark or light, color-blind, vibrant) to everything: the
        app's palette and style, the icons, the toolbar, the map, and each page's colors."""
        app = QApplication.instance()
        theme.set_mode(self.dark, self.colorblind, self.vibrant)
        app.setPalette(theme.palette(self.dark))
        self.colors = theme.colors(self.dark)
        self.view.setBackgroundBrush(self.colors["map_bg"])
        c = {k: v.name() for k, v in self.colors.items()}
        app.setStyleSheet(theme.stylesheet(c))  # one look for every standard widget
        text = c["text"]
        self.act_rescan.setIcon(icons.icon("refresh", text))
        self.act_settings.setIcon(icons.icon("settings", text))
        self.act_flash.setIcon(icons.icon("flash", text))
        self.act_audio.setIcon(icons.icon("audio", text))
        self.act_unresolved.setIcon(icons.icon("unresolved", text))
        self.act_addresses.setIcon(icons.icon("address", text))
        self.act_pa.setIcon(icons.icon("pa", text))
        self.act_internet.setVisible(self.view.map.gear_nodes)  # (not in the original style)
        self.act_sidebar.setIcon(icons.icon("sidebar", text))
        for name, button in self.view.zoom_buttons.items():
            button.setIcon(icons.icon(name, text))
        for button in self.tool_buttons:
            button.setStyleSheet(
                "QToolButton#tool { border: none; border-radius: 6px; }"
                "QToolButton#tool:hover { background: %(row_hover)s; }"
                "QToolButton#tool:checked { background: %(row_selected)s; }" % c)
        self.search_icon.setIcon(icons.icon("search", c["muted"], 16))
        # The segmented control and search field, in the theme's colors.
        segmented = (
            "QToolButton { border: 1px solid %(border)s; background: %(panel)s; color: %(text)s;"
            " padding: 4px 16px; margin: 0; border-left-width: 0; }"
            "QToolButton#first { border-left-width: 1px; border-top-left-radius: 6px;"
            " border-bottom-left-radius: 6px; }"
            "QToolButton#last { border-top-right-radius: 6px; border-bottom-right-radius: 6px; }"
            "QToolButton:checked { background: %(accent)s; color: %(accent_text)s;"
            " border-color: %(accent)s; }"
            "QToolButton:disabled { color: %(faint)s; background: %(window)s; }" % c)
        self.pages.setStyleSheet(segmented)
        self.net_switch.setStyleSheet(segmented.replace("padding: 4px 16px", "padding: 2px 10px"))
        self.connections_page.canvas.colors = self.colors
        self.connections_page.canvas.update()
        self.search_field.setStyleSheet(
            "QLineEdit#search { border: 1px solid %(border)s; border-radius: 6px;"
            " padding: 3px 6px; background: %(base)s; color: %(text)s; }"
            "QLineEdit#search:focus { border-color: %(accent)s; }" % c)
        self.search_count.setStyleSheet("color: %(muted)s; padding-right: 6px;" % c)
        # The map's zoom buttons: one rounded group, like the Primary / Secondary / Both control.
        self.view.buttons.setStyleSheet(
            "QFrame#zoom { border: 1px solid %(border)s; border-radius: 6px;"
            " background: %(panel)s; }"
            "QToolButton { border: none; color: %(text)s; padding: 0; }"
            "QToolButton:hover { background: %(row_hover)s; border-radius: 4px; }"
            "QToolButton:checked { background: %(accent)s; border-radius: 4px; }"
            "QFrame#zoomDivider { background: %(border)s; }" % c)
        for dock in (self.status_dock, self.details_dock):
            dock.titleBarWidget().setStyleSheet(
                "color: %(muted)s; font-weight: 600; padding: 8px 10px 4px 10px;" % c)
        self._redraw()
        if self.model and hasattr(self, "clock_page"):
            # Every page in the new colors (the map is redrawn above).
            self._refresh_pages(TABLE_PAGES)
            self._fill_issues()
        if all(hasattr(self, a) for a in ("engine_error", "interfaces", "scanning")):
            self._show_connection()

    def set_colorblind(self, on):
        """Color-blind mode (Settings): colors that everyone can distinguish, with errors and
        warnings also marked by shape."""
        self.colorblind = on
        self.settings.setValue("colorblind", on)
        self.log_page.add([eventlog.entry("info", "Settings", "Color-blind mode %s"
                                          % ("on" if on else "off"))])
        self.apply_theme()
        self.log_page.recolor()

    def set_vibrant(self, on):
        """Vibrant Colors (Settings → Appearance): network equipment's header bars in their
        full color."""
        self.vibrant = on
        self.settings.setValue("vibrant", on)
        self.apply_theme()

    def _toggle_theme(self, dark):
        """Dark Theme (Settings → Appearance): switch between dark and light, and remember the
        choice."""
        self.dark = dark
        self.settings.setValue("dark", dark)
        self.apply_theme()
