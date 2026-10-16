# PyInstaller recipe for the packaged app:
#   pyinstaller packaging/network_mapper.spec
# macOS: dist/Network Mapper.app (for the Mac it's built on: Apple Silicon or Intel)
# Windows: dist/NetworkMapper.exe (one file, with a console window showing what it's doing)
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
sys.path.insert(0, ROOT)
from dante_mapper import __version__  # noqa: E402

ICON = os.path.join(SPECPATH, "icon.png")  # converted to .icns / .ico by Pillow

a = Analysis(
    [os.path.join(SPECPATH, "launch.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "dante_mapper", "web"), "dante_mapper/web")],
    excludes=["tkinter", "unittest", "pydoc", "test"],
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
            "LSMinimumSystemVersion": "11.0",
            # No Dock icon: the app is the page in the browser, with its own Quit button.
            "LSUIElement": True,
            "NSHighResolutionCapable": True,
            "NSLocalNetworkUsageDescription":
                "Network Mapper finds the audio devices, switches and computers on your "
                "network to draw the map.",
        },
    )
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="NetworkMapper",
              console=True, icon=ICON, upx=False)
