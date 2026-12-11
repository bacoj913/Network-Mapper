"""The Company Profile Manager on its own: python -m dante_mapper.profilemanager

It writes a company profile (company.py) and saves it plain or locked with a vendor key. The
same window opens from the application's File → Company Profile Manager…."""

import sys


def main():
    """Open the Manager window and run until it closes. Returns the exit code."""
    try:
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
    except ImportError as err:
        print("The Company Profile Manager requires PySide6 (pip install -r "
              "requirements.txt): %s" % err)
        return 2
    from .gui import profilemanager, theme
    from .gui.window import APP_NAME, CalmStyle
    from .gui.widgets import install_keyboard_focus
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("NetworkMapper")
    app.setStyle(CalmStyle("Fusion"))
    install_keyboard_focus(app)
    settings = QSettings()
    dark = settings.value("dark", True, type=bool)
    theme.set_mode(dark)
    app.setPalette(theme.palette(dark))
    app.setStyleSheet(theme.stylesheet({k: v.name() for k, v in theme.colors(dark).items()}))
    window = profilemanager.ManagerWindow(settings)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
