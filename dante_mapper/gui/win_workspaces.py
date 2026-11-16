"""Workspaces (the Workspace menu). Part of the main window (window.MainWindow)."""

import json

from PySide6.QtWidgets import QInputDialog, QLineEdit, QMessageBox

from .winbase import APP_NAME, PAGES, RENAMED_PAGES, STATE_VERSION, VIEWS, WORKSPACES


class WorkspacesMixin:
    """Workspaces (the Workspace menu).
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- workspaces (the Workspace menu) -----------------------------------------------------

    def saved_workspaces(self):
        """{name: workspace}: the workspaces that the user has saved."""
        try:
            return json.loads(self.settings.value("workspaces") or "{}")
        except (TypeError, ValueError):
            return {}

    def _fill_workspaces(self):
        """Fill the Workspace menu: the built-in workspaces, the user's, and save, delete and
        reset."""
        menu = self.workspace_menu
        menu.clear()
        current = self.settings.value("workspace", "Default")
        saved = self.saved_workspaces()
        for name in list(WORKSPACES) + ([None] if saved else []) + sorted(saved):
            if name is None:
                menu.addSeparator()
                continue
            act = menu.addAction(name, lambda n=name: self.use_workspace(n))
            act.setCheckable(True)
            act.setChecked(name == current)
        menu.addSeparator()
        menu.addAction("Save Workspace…", self.save_workspace)
        if saved:
            delete = menu.addMenu("Delete Workspace")
            for name in sorted(saved):
                delete.addAction(name, lambda n=name: self.delete_workspace(n))
        menu.addAction("Reset to Default", lambda: self.use_workspace("Default"))
        menu.addSeparator()
        menu.addAction("Workspace Settings…", lambda: self.edit_settings("Workspace"))

    def workspace_now(self):
        """What a saved workspace keeps: the panels and their sizes, the page, the network
        shown and the filters."""
        import base64
        return {"state": base64.b64encode(bytes(self.saveState(STATE_VERSION))).decode(),
                "status": self.status_dock.isVisible(),
                "details": not self.details_user_hidden,
                "page": PAGES[self.tabs.currentIndex()], "network": self.network_view,
                "audio_only": self.act_audio.isChecked(),
                "labels": self.act_labels.isChecked(),
                "pa_view": self.act_pa.isChecked(), "view": self.view_mode,
                "use_naming_profile": self.act_use_profile.isChecked()}

    def save_workspace(self):
        """Ask for a name and save the window's current layout as a workspace. True if
        saved."""
        name, ok = QInputDialog.getText(self, "Save Workspace", "Workspace name:",
                                        QLineEdit.Normal, "")
        name = name.strip()
        if not ok or not name:
            return
        if name in WORKSPACES:
            QMessageBox.information(self, APP_NAME, "“%s” is a built-in workspace. Choose "
                                    "another name." % name)
            return
        saved = self.saved_workspaces()
        saved[name] = self.workspace_now()
        self.settings.setValue("workspaces", json.dumps(saved))
        self.settings.setValue("workspace", name)
        return True

    def delete_workspace(self, name):
        """Forget the saved workspace `name`."""
        saved = self.saved_workspaces()
        saved.pop(name, None)
        self.settings.setValue("workspaces", json.dumps(saved))
        if self.settings.value("workspace") == name:
            self.settings.setValue("workspace", "Default")

    def use_workspace(self, name):
        """Arrange the window as workspace `name` specifies: panels, page, network and
        filters."""
        import base64
        space = WORKSPACES.get(name) or self.saved_workspaces().get(name)
        if not space:
            return
        if space.get("state"):
            try:
                self.restoreState(base64.b64decode(space["state"]), STATE_VERSION)
            except (ValueError, TypeError):
                pass
        self.status_dock.setVisible(space.get("status", True))
        self.details_dock.setVisible(space.get("details", True))
        self.map_details = space.get("details", True)
        self.last_page = self._page()
        if self.last_page == "Network":
            self._details_by_user(space.get("details", True))
        else:
            self.details_user_hidden = not space.get("details", True)
        for dock in (self.status_dock, self.details_dock):
            dock.setFloating(False)
        page = space.get("page", 0)  # a page's name (older workspaces: its number)
        old_pages = ("Network", "Devices", "Flows", "Switches", "Log")
        if isinstance(page, int):
            page = old_pages[page] if 0 <= page < len(old_pages) else "Network"
        page = RENAMED_PAGES.get(page, page)
        self.tabs.setCurrentIndex(PAGES.index(page) if page in PAGES else 0)
        if "network" in space and space["network"] != self.network_view:
            self.show_network(space["network"])
        if "audio_only" in space and space["audio_only"] != self.act_audio.isChecked():
            self.act_audio.setChecked(space["audio_only"])
            self._audio_only()
        if "labels" in space and space["labels"] != self.act_labels.isChecked():
            self.act_labels.setChecked(space["labels"])
            self._redraw()
        if "use_naming_profile" in space and \
                space["use_naming_profile"] != self.act_use_profile.isChecked():
            self.act_use_profile.setChecked(space["use_naming_profile"])
            self._use_profile_toggled()
        # Its view (older workspaces and the built-in ones: PA View on or off).
        self.set_view(space.get("view") or ("pa" if space.get("pa_view") else "audio"))
        self.settings.setValue("workspace", name)

    def set_view(self, key):
        """Show the map as Network View (the ordinary map), PA View or Comms View."""
        self.view_mode = key if key in VIEWS else "audio"
        self.settings.setValue("view_mode", self.view_mode)
        self._show_view()
        if self.model:
            self._redraw()
            self._fill_devices()
            self._fill_issues()

    def _show_view(self):
        """Every control that shows the view, without each calling back to set_view."""
        self.act_pa.blockSignals(True)
        self.act_pa.setChecked(self.view_mode == "pa")
        self.act_pa.blockSignals(False)
        self.view_actions[self.view_mode].setChecked(True)
        if hasattr(self, "view_box"):
            self.view_box.setCurrentIndex(self.view_box.findData(self.view_mode))
