"""Live preview of one window: python -m dante_mapper.gui.preview "Cable Tape"

Opens the window on its own (data from private/preview.nmmap, or the demo network), in the
app's theme, and rebuilds it each time its code is saved (pyside-widget-reloader:
pip install pyside-widget-reloader). `--list` lists the windows; `--light` for the light
theme. Saving a file the window uses (theme.py, widgets.py) also rebuilds it."""

import sys

from PySide6.QtWidgets import QApplication


def themed_app(dark):
    """A QApplication class in the app's theme (the reloader makes the application)."""
    class ThemedApp(QApplication):
        def __init__(self, argv):
            super().__init__(argv)
            self.setOrganizationName("NetworkMapperPreview")  # (not the app's own settings)
            self.setApplicationName("Network Mapper Preview")
            from . import theme
            theme.set_mode(dark)
            self.setPalette(theme.palette(dark))
            self.setStyleSheet(theme.stylesheet(
                {k: v.name() for k, v in theme.colors(dark).items()}))
    return ThemedApp


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    from . import previews
    if not args or "--list" in args:
        print("Windows: " + ", ".join(previews.PREVIEWS))
        return 0 if args else 2
    dark = "--light" not in args
    name = " ".join(a for a in args if not a.startswith("--"))
    preview = previews.PREVIEWS.get(name) or next(
        (c for n, c in previews.PREVIEWS.items() if n.lower() == name.lower()), None)
    if preview is None:
        print("No window %r. Windows: %s" % (name, ", ".join(previews.PREVIEWS)))
        return 2
    try:
        from pwreloader import ReloaderWindow, start_reloaders
        from pwreloader import module as pw_module
    except ImportError:
        print("Needs pyside-widget-reloader: .venv/bin/python -m pip install "
              "pyside-widget-reloader")
        return 1
    import os
    # (Files of the app's gui folder that the window uses are watched too.)
    pw_module.project_dir = __import__("pathlib").Path(os.path.dirname(__file__))
    print("Previewing %s with %s. Save its code to see changes; close the window to stop." % (
        name, previews.map_path() or "the demo network"))
    start_reloaders([ReloaderWindow(preview, 500, check_sub_modules=True,
                                    reload_sub_modules=True, always_on_top=False,
                                    size=(1100, 760), custom_qapplication=themed_app(dark))],
                    debug_mode=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
