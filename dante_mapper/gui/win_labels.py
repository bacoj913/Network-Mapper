"""The user's labels for devices, and quick-select groups. Part of the main window
(window.MainWindow)."""

import json

from PySide6.QtWidgets import QInputDialog, QLineEdit, QMenu

from .. import company, layout as L, topology

from .winbase import KNOWN_NAMES


class LabelsMixin:
    """The user's labels for devices, and quick-select groups.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- the user's labels for devices -----------------------------------------------------

    @staticmethod
    def label_key(device):
        """The key under which a label is stored: the device's first MAC address (unchanged
        across rescans and new IP addresses), otherwise its own name."""
        macs = device.get("macs") or []
        return macs[0].lower() if macs else "name:" + (device.get("original_name") or
                                                       device["name"])

    def labels(self):
        """{label key: label}: the names that the user has given to devices."""
        try:
            return json.loads(self.settings.value("labels") or "{}")
        except (TypeError, ValueError):
            return {}

    def placements(self):
        """Devices that the user has placed under an unmanaged switch or access point:
        {device key: the key of the device it is placed under}."""
        try:
            return json.loads(self.settings.value("placements") or "{}")
        except (TypeError, ValueError):
            return {}

    def place(self, device, gear=None):
        """Place a device under a router, access point or switch drawn as a node (None: back
        to where the scan found it). Stored by MAC address, like labels."""
        placements = self.placements()
        key = self.label_key(device)
        if gear is None:
            placements.pop(key, None)
        else:
            placements[key] = self.label_key(gear)
        self.settings.setValue("placements", json.dumps(placements))
        self.set_model(self.raw_model)

    def _labeled(self, model):
        """The model with the user's labels as the devices' names (their own names kept as
        original_name), and the user's placements (placed_under: a network device's id)."""
        if not model:
            return model
        vlan_info = self.vlan_info()
        if vlan_info:  # Settings → Switches → VLANs: each VLAN's label, color and usage
            model = dict(model, switches=[
                dict(s, vlans={vid: dict(v, label=vlan_info.get(str(vid), {}).get("label", ""),
                                         color=vlan_info.get(str(vid), {}).get("color", ""),
                                         usage=vlan_info.get(str(vid), {}).get("usage", ""))
                               for vid, v in (s.get("vlans") or {}).items()})
                for s in model.get("switches", [])], vlan_info=vlan_info)
        model = self._remembered(model)
        labels = self.labels()
        placements = self.placements()
        if placements:
            by_key = {self.label_key(d): d["id"] for d in model["devices"]
                      if d["kind"] == "network"}
            devices = []
            for d in model["devices"]:
                under = by_key.get(placements.get(self.label_key(d)))
                devices.append(dict(d, placed_under=under) if under and under != d["id"] else d)
            model = dict(model, devices=devices)
        if not labels:
            return model
        model = dict(model)
        names = {}
        devices = []
        for d in model["devices"]:
            label = labels.get(self.label_key(d))
            if label and label != d["name"]:
                d = dict(d, name=label, original_name=d["name"])
                names[d["id"]] = label
            devices.append(d)
        model["devices"] = devices
        model["flows"] = [dict(f, tx_name=names.get(f["tx"], f["tx_name"]),
                               rx_name=names.get(f["rx"], f["rx_name"])) for f in model["flows"]]
        return model

    def _remembered(self, model):
        """The model with each device found without a name ("Microchip Technology device":
        known only from a switch's MAC table, or not answering for its name) named as in an
        earlier scan, by its MAC (remembered_name: True). The names found are remembered."""
        try:
            known = json.loads(self.settings.value("known_names") or "{}")
        except (TypeError, ValueError):
            known = {}
        before = dict(known)
        devices = []
        for d in model["devices"]:
            macs = [m.lower() for m in d.get("macs") or []]
            if d.get("kind") == "self" or not macs:
                devices.append(d)
            elif topology.unresolved(d):
                name = next((known[m] for m in macs if m in known), None)
                devices.append(dict(d, name=name, remembered_name=True) if name else d)
            else:
                for mac in macs:
                    if known.get(mac) != d["name"]:
                        known.pop(mac, None)
                        known[mac] = d["name"]
                devices.append(d)
        if known != before:
            if len(known) > KNOWN_NAMES:  # (the most recent kept)
                known = dict(list(known.items())[-KNOWN_NAMES:])
            self.settings.setValue("known_names", json.dumps(known))
        names = {d["id"]: d["name"] for d in devices if d.get("remembered_name")}
        if not names:
            return model
        return dict(model, devices=devices, flows=[
            dict(f, tx_name=names.get(f["tx"], f["tx_name"]),
                 rx_name=names.get(f["rx"], f["rx_name"])) for f in model["flows"]])

    def vlan_info(self):
        """{VLAN number as text: {"label", "color", "usage"}}: Settings → Switches → VLANs
        over the company profile's, field by field."""
        try:
            own = json.loads(self.prefs.get("vlan_labels") or "{}")
        except ValueError:
            own = {}
        info = {k: dict(v) for k, v in ((self.active_company() or {}).get("vlan_info")
                                        or {}).items()}
        for vid, value in (own if isinstance(own, dict) else {}).items():
            info.setdefault(str(vid), {}).update(company.vlan_entry(value))
        return {k: v for k, v in info.items() if v}

    def vlan_labels(self):
        """{VLAN number as text: label} (see vlan_info)."""
        return {k: v["label"] for k, v in self.vlan_info().items() if v.get("label")}

    def rename(self, device_id=None):
        """Give a device a label of the user's choice; an empty label restores the device's
        own name."""
        if not device_id:
            if not self.selected or self.selected[0] != "device":
                return
            device_id = self.selected[1]
        d = self._device(device_id)
        if not d:
            return
        own = d.get("original_name") or d["name"]
        text, ok = QInputDialog.getText(
            self, "Rename Device", "Label for %s (empty: device name):" % own,
            QLineEdit.Normal, d["name"] if d.get("original_name") else "")
        if not ok:
            return
        self.set_label(d, text.strip())

    def set_label(self, device, text):
        """Give `device` the label `text` (empty, or its own name, restores its own name)."""
        labels = self.labels()
        key = self.label_key(device)
        if text and text != (device.get("original_name") or device["name"]):
            labels[key] = text
        else:
            labels.pop(key, None)
        self.settings.setValue("labels", json.dumps(labels))
        self.set_model(self.raw_model)

    # --- quick-select groups ---------------------------------------------------------------

    def groups(self):
        """{name: [label keys]}: the user's groups of devices, stored by MAC address like
        labels."""
        try:
            found = json.loads(self.settings.value("groups", "{}") or "{}")
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def _save_groups(self, groups):
        """Remember the user's groups ({name: [label keys]})."""
        self.settings.setValue("groups", json.dumps(groups))

    def group_ids(self, name):
        """The ids, on this map, of the devices in group `name`."""
        keys = set(self.groups().get(name) or [])
        return {d["id"] for d in (self.model or {}).get("devices", [])
                if self.label_key(d) in keys}

    def in_group(self, device):
        """True if the group shown includes this device (network equipment and this computer
        are always shown: the map needs them)."""
        if self.group is None:
            return True
        return device["kind"] in ("network", "self") or device["id"] in self._group_now

    def _grouped(self, model):
        """`model` cut down to the group shown (its flows too), without the devices Hide
        Unresolved Devices hides."""
        if not model or (self.group is None and not self.act_unresolved.isChecked() and
                         self.view_mode != "comms"):
            return model
        devices = [d for d in model["devices"]
                   if (self.group is None or self.in_group(d)) and self.in_view(d) and
                   not (self.act_unresolved.isChecked() and topology.unresolved(d))]
        kept = {d["id"] for d in devices}
        return dict(model, devices=devices,
                    flows=[f for f in model["flows"] if f["rx"] in kept and f["tx"] in kept])

    def use_group(self, name):
        """Show only group `name` on every page (None: every device)."""
        self.group = name if name in self.groups() else None
        self._group_now = self.group_ids(self.group) if self.group else set()
        self.mode_label.setText("  Showing group “%s”" % self.group if self.group else "")
        if self.model:
            self._redraw(fit=True)
            self._fill_devices()
            self._fill_flows()
            self._fill_issues()

    def new_group(self, device_ids=()):
        """Ask for a name and create a group containing `device_ids` (if a group of that name
        exists, the devices are added to it)."""
        name, ok = QInputDialog.getText(self, "New Group", "Group name:")
        name = name.strip()
        if not ok or not name:
            return
        groups = self.groups()
        keys = set(groups.get(name) or [])
        keys |= {self.label_key(d) for d in self.model["devices"] if d["id"] in device_ids}
        groups[name] = sorted(keys)
        self._save_groups(groups)
        self._fill_issues()

    def rename_group(self, name):
        """Ask for a new name for group `name` (with an existing group's name, the two groups
        are merged)."""
        new, ok = QInputDialog.getText(self, "Rename Group", "Group name:", text=name)
        new = new.strip()
        groups = self.groups()
        if not ok or not new or new == name or name not in groups:
            return
        groups[new] = sorted(set(groups.pop(name)) | set(groups.get(new) or []))
        self._save_groups(groups)
        if self.group == name:
            self.sidebar.group = new
            self.use_group(new)
        else:
            self._fill_issues()

    def delete_group(self, name):
        """Delete group `name` (its devices remain); if it is shown, show every device
        again."""
        groups = self.groups()
        groups.pop(name, None)
        self._save_groups(groups)
        if self.group == name:
            self.sidebar.group = None
            self.use_group(None)
        else:
            self._fill_issues()

    def set_in_group(self, name, device, on):
        """Add `device` to group `name` (`on`), or remove it."""
        groups = self.groups()
        keys = set(groups.get(name) or [])
        (keys.add if on else keys.discard)(self.label_key(device))
        groups[name] = sorted(keys)
        self._save_groups(groups)
        if self.group == name:
            self.use_group(name)
        else:
            self._fill_issues()

    def _group_menu(self, name, pos):
        """The sidebar's context menu for groups (`name`: the group clicked, if any)."""
        menu = QMenu(self)
        menu.addAction("New Group…", self.new_group)
        if name:
            menu.addSeparator()
            menu.addAction("Show “%s”" % name, lambda: (setattr(self.sidebar, "group", name),
                                                        self.use_group(name)))
            menu.addAction("Rename…", lambda: self.rename_group(name))
            menu.addAction("Delete Group", lambda: self.delete_group(name))
            amps = [i for i in self.group_ids(name)
                    if (self._device(i) or {}).get("unica")]
            if amps:
                menu.addSeparator()
                menu.addAction("Turn On Amplifiers (%d)" % len(amps),
                               lambda: self.amp_power(amps, True))
                menu.addAction("Standby Amplifiers (%d)" % len(amps),
                               lambda: self.amp_power(amps, False))
        if self.group:
            menu.addSeparator()
            menu.addAction("Show All Devices", lambda: (setattr(self.sidebar, "group", None),
                                                        self.use_group(None)))
        menu.exec(pos)

    def audio_only(self, device):
        """True if Audio Devices Only, Hide Unresolved Devices or Comms View hides this
        device."""
        return (self.act_audio.isChecked() and device["kind"] in L.HIDDEN_KINDS) or \
            (self.act_unresolved.isChecked() and topology.unresolved(device)) or \
            not self.in_view(device)

    def in_view(self, device):
        """Whether the view shown includes this device: Comms View, only intercom devices
        (with the network equipment and this computer); the others, every device."""
        return self.view_mode != "comms" or topology.comms_device(device) or \
            device["kind"] in ("network", "self")

    # The Secondary and Both buttons' tooltip while there is no secondary network.
    NO_SECONDARY = "No secondary network found"

    def _network_switch(self):
        """Primary / Secondary / Both, always present, as in Dante Controller. Without a
        secondary network, Secondary and Both are dimmed (with a tooltip that explains why)
        and the map shows the primary network. Returns the network to draw."""
        redundant = bool(self.model) and topology.has_secondary(self.model)
        view = self.network_view if redundant else "primary"
        tips = {"primary": "Primary network",
                "secondary": "Secondary (redundant) network",
                "both": "Both networks, each device shown once"}
        for key, button in self.net_buttons.items():
            button.setEnabled(redundant or key == "primary")
            button.setToolTip(tips[key] if redundant or key == "primary" else
                              self.NO_SECONDARY)
            button.setChecked(key == view)
        for key, act in getattr(self, "net_actions", {}).items():
            act.setEnabled(redundant or key == "primary")
            act.blockSignals(True)
            act.setChecked(key == view)
            act.blockSignals(False)
        return view

    def show_network(self, network):
        """Show the primary or the secondary network on the map, or both."""
        self.network_view = network
        self.settings.setValue("network_view", network)
        for key, button in self.net_buttons.items():
            button.setChecked(key == network)
        for key, act in self.net_actions.items():
            act.blockSignals(True)
            act.setChecked(key == network)
            act.blockSignals(False)
        self._redraw(fit=True)
