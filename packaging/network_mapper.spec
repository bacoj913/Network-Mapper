# PyInstaller recipe for the app:
#   pyinstaller packaging/network_mapper.spec
# macOS: dist/Network Mapper.app (for the Mac it's built on: Apple Silicon or Intel)
# Windows: dist/NetworkMapper.exe (one file)
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
sys.path.insert(0, ROOT)
from dante_mapper import __version__  # noqa: E402

ICON = os.path.join(SPECPATH, "icon.png")  # converted to .icns / .ico by Pillow
# The app's own files: (kind, name, extension).
FILE_TYPES = (("profile", "Company Profile", "nmprofile"), ("map", "Map", "nmmap"),
              ("design", "Offline Design", "nmdesign"))

from PyInstaller.utils.hooks import collect_submodules  # noqa: E402

# Every module of the packages loaded inside functions or by name at run time, so that the
# application needs nothing installed (checked after the build: --check-deps).
EXTRA = collect_submodules("paramiko") + collect_submodules("cryptography.hazmat")

a = Analysis(
    [os.path.join(SPECPATH, "launch.py")],
    pathex=[ROOT],
    hiddenimports=[
        # Imported inside functions (the window only when there's one to show).
        "dante_mapper.gui.window",
        # SSH for switches that do not answer SNMP (switchcli.py imports it when needed), and
        # the encryption for SNMPv3 and locked company profiles.
        "paramiko", *EXTRA,
        # The RTA (monitoring.py imports it when the page is made): numpy and Qt's audio input.
        "dante_mapper.gui.rtaview", "numpy", "PySide6.QtMultimedia",
        # Qt's Python layer (shiboken6) loads these from code embedded in it at startup,
        # where PyInstaller can't see them. Without them the app dies before its window opens.
        "__future__", "inspect", "typing", "textwrap", "keyword", "enum", "functools",
    ],
    # The tests and the self-test stay out of the apps people download: they're run from the
    # source code instead (.github/workflows/build.yml).
    excludes=["tkinter", "tests", "dante_mapper.gui.selftest",
              # (the live preview: a development tool)
              "dante_mapper.gui.preview", "dante_mapper.gui.previews", "pwreloader"],
    # The makers' MAC prefixes (hosts.py reads it beside the package).
    datas=[(os.path.join(ROOT, "dante_mapper", "data", "oui.txt.gz"), "dante_mapper/data")],
)
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Network Mapper",
              console=False, icon=ICON)
    coll = COLLECT(exe, a.binaries, a.datas, name="Network Mapper")
    app = BUNDLE(
        coll,
        name="Network Mapper.app",
        icon=ICON,
        bundle_identifier="io.github.bacoj913.networkmapper",
        version=__version__,
        info_plist={
            "CFBundleDisplayName": "Network Mapper",
            "CFBundleShortVersionString": __version__,
            "LSMinimumSystemVersion": "14.0",  # Qt 6.12's oldest macOS
            "NSHighResolutionCapable": True,
            # The RTA reads Dante Virtual Soundcard as an audio input: macOS asks first.
            "NSMicrophoneUsageDescription": "The RTA reads the channels Dante Virtual "
                                            "Soundcard receives.",
            "NSRequiresAquaSystemAppearance": False,  # follow dark mode in dialogs
            # macOS asks "Allow Network Mapper to find devices on local networks?" the first
            # time, with this text (like Dante Controller does).
            "NSLocalNetworkUsageDescription":
                "Network Mapper finds the audio devices, switches and computers on your "
                "network to draw the map, and changes their audio routing when you ask.",
            "NSBonjourServices": ["_netaudio-arc._udp", "_netaudio-cmc._udp",
                                  "_netaudio-dbc._udp", "_netaudio-chan._udp",
                                  "_services._dns-sd._udp"],
            # Company profiles (.nmprofile), maps (.nmmap) and offline designs (.nmdesign)
            # open with the app from the Finder.
            "UTExportedTypeDeclarations": [{
                "UTTypeIdentifier": "io.github.bacoj913.networkmapper." + kind,
                "UTTypeDescription": "Network Mapper " + name,
                "UTTypeConformsTo": ["public.data"],
                "UTTypeTagSpecification": {"public.filename-extension": [extension]},
            } for kind, name, extension in FILE_TYPES],
            "CFBundleDocumentTypes": [{
                "CFBundleTypeName": "Network Mapper " + name,
                "CFBundleTypeRole": "Editor" if kind != "profile" else "Viewer",
                "LSHandlerRank": "Owner",
                "LSItemContentTypes": ["io.github.bacoj913.networkmapper." + kind],
            } for kind, name, extension in FILE_TYPES],
        },
    )
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="NetworkMapper",
              console=False, icon=ICON, upx=False)
