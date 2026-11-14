"""Milan / AVB access on a Mac (the scanner helper). Part of the main window (window.MainWindow)."""

import threading

from PySide6.QtWidgets import QMessageBox

from .. import engine


class AvbAccessMixin:
    """Milan / AVB access on a Mac (the scanner helper).
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- Milan / AVB access on a Mac ------------------------------------------------------

    def offer_avb_setup(self):
        """The first start on a Mac without access to raw Ethernet: offer the one-time
        setup."""
        box = QMessageBox(self)
        box.setWindowTitle("Milan / AVB Devices")
        box.setText("Also discover Milan / AVB devices?")
        box.setInformativeText(
            "Milan / AVB uses raw Ethernet, which macOS limits to administrators. A one-time "
            "setup (as for Wireshark) removes the password prompt. Dante devices and switches "
            "are found either way.")
        setup = box.addButton("Set Up…", QMessageBox.AcceptRole)
        box.addButton("Not Now", QMessageBox.RejectRole)
        box.setDefaultButton(setup)
        box.exec()
        if box.clickedButton() is setup:
            self.setup_avb()
        else:
            self.settings.setValue("avb_setup", "declined")
            self.set_engine(engine.LocalEngine(), "No Milan / AVB: Scan → Set Up Milan / AVB "
                                                  "Access")

    def setup_avb(self):
        """The one-time setup (one password prompt); this session then scans everything at
        once."""
        self.mode_label.setText("Waiting for the administrator password…")

        def work():
            """On a background thread: run the setup, then hand over the scanner."""
            helper = engine.setup_mac_bpf()
            if helper:
                self.settings.setValue("avb_setup", "done")
                self.set_engine(helper, "Full scan (Milan / AVB included)")
            elif not self.engine:
                self.set_engine(engine.LocalEngine(), "No Milan / AVB: Scan → Set Up Milan / "
                                                      "AVB Access")
            else:
                self.mode_label.setText("Milan / AVB access was not set up")

        threading.Thread(target=work, daemon=True).start()

    def remove_avb(self):
        """Scan → Remove Milan / AVB Access: undo the one-time Mac setup."""
        if engine.remove_mac_bpf():
            self.settings.setValue("avb_setup", "declined")
            self.mode_label.setText("Milan / AVB access removed (takes effect after a restart)")

    def _avb_menu(self):
        """Before the Scan menu opens: show Set Up or Remove Milan / AVB Access, whichever
        currently applies."""
        installed = engine.bpf_installed()
        self.act_avb_setup.setVisible(not engine.bpf_ready() or not installed)
        self.act_avb_setup.setEnabled(not engine.bpf_ready())
        self.act_avb_remove.setVisible(installed)

    def manual_rescan(self):
        """A rescan requested by the user (the button, F5): the Log records it, with what it
        found."""
        self.log_rescan = True
        self.rescan(forced=True)

    def ping(self, name, ip):
        """Ping a device (4 echo requests, with the system's own ping): whether it responds,
        and how quickly. It is read-only, so it always works (even with routing changes off)."""
        if self.offline_mode:
            self.details.show_note("Working offline: go back online to ping devices.")
            return
        self.details.show_note("Pinging %s (%s)…" % (name, ip))
        self.mode_label.setText("Pinging %s…" % name)

        def work():
            """On a background thread: ping, then report back through pingDone."""
            reached, text = engine.ping(ip)
            self.pingDone.emit(name, text, reached)

        threading.Thread(target=work, daemon=True).start()
