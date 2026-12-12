"""Package the Linux build (dist/NetworkMapper, from packaging/network_mapper.spec) for
installing:

    python3 packaging/linux_package.py deb OUT_DIR
        OUT_DIR/network-mapper_<version>_<arch>.deb: installs the app in /opt/network-mapper,
        the command network-mapper, and its entry and icon in the applications menu.
    python3 packaging/linux_package.py appdir OUT_DIR
        OUT_DIR/NetworkMapper.AppDir, for appimagetool to make the AppImage (one file that
        runs on most distributions, nothing to install).

Uses the standard library, dpkg-deb (on Debian and Ubuntu), and Pillow for the icon."""

import os
import platform
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from dante_mapper import __version__  # noqa: E402

BINARY = os.path.join(ROOT, "dist", "NetworkMapper")
ICON = os.path.join(ROOT, "packaging", "icon.png")
DESKTOP = """[Desktop Entry]
Type=Application
Name=Network Mapper
GenericName=Audio Network Map
Comment=Map Dante and Milan / AVB audio networks: devices, switches, flows and clocks
Exec={exec} %F
Icon=network-mapper
MimeType=application/x-nmprofile;application/x-nmmap;application/x-nmdesign;
Terminal=false
Categories=AudioVideo;Audio;Network;Utility;
Keywords=Dante;AVB;Milan;switch;VLAN;intercom;
"""


# Company profiles (.nmprofile), maps (.nmmap) and offline designs (.nmdesign): file types of
# their own, opened with the app.
MIME = """<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="application/x-nmprofile">
    <comment>Network Mapper Company Profile</comment>
    <glob pattern="*.nmprofile"/>
  </mime-type>
  <mime-type type="application/x-nmmap">
    <comment>Network Mapper Map</comment>
    <glob pattern="*.nmmap"/>
  </mime-type>
  <mime-type type="application/x-nmdesign">
    <comment>Network Mapper Offline Design</comment>
    <glob pattern="*.nmdesign"/>
  </mime-type>
</mime-info>
"""


# The app's id (reverse domain, as AppStream requires: appimagetool fails the build without
# it): the .desktop and AppStream files are named after it.
APP_ID = "io.github.bacoj913.NetworkMapper"

# The AppStream description (appimagetool and software centers read it). Its id matches the
# .desktop file's name.
METAINFO = """<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>{app_id}</id>
  <metadata_license>MIT</metadata_license>
  <project_license>MIT</project_license>
  <name>Network Mapper</name>
  <summary>Map Dante and Milan / AVB audio networks</summary>
  <description>
    <p>Devices, switches, VLANs, flows and clocks of an audio network, with the problems
    found, on one map.</p>
  </description>
  <launchable type="desktop-id">{app_id}.desktop</launchable>
  <url type="homepage">https://github.com/bacoj913/Network-Mapper</url>
  <developer id="io.github.bacoj913">
    <name>Network Mapper contributors</name>
  </developer>
  <categories>
    <category>AudioVideo</category>
    <category>Network</category>
  </categories>
  <releases>
    <release version="{version}" date="{date}"/>
  </releases>
  <content_rating type="oars-1.1"/>
</component>
"""


def _release_date():
    """The release date AppStream requires (appimagetool fails without one): today in UTC,
    or SOURCE_DATE_EPOCH's when set."""
    import time
    when = int(os.environ.get("SOURCE_DATE_EPOCH") or time.time())
    return time.strftime("%Y-%m-%d", time.gmtime(when))


def arch():
    """The Debian name of this machine's architecture."""
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())


def _copy(source, target, mode=0o644):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copyfile(source, target)
    os.chmod(target, mode)


def _write(target, text, mode=0o644):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(target, mode)


def _icon(target, size=256):
    """The app's icon at `size` pixels (the icon theme's folder says its size)."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        from PIL import Image
        Image.open(ICON).resize((size, size), Image.LANCZOS).save(target, "PNG")
    except ImportError:  # (without Pillow: the full-size icon, which still shows)
        shutil.copyfile(ICON, target)
    os.chmod(target, 0o644)


def deb(out):
    """Build the .deb in `out`; returns its path."""
    name = "network-mapper_%s_%s.deb" % (__version__, arch())
    tree = os.path.join(out, "deb-tree")
    shutil.rmtree(tree, ignore_errors=True)
    _copy(BINARY, os.path.join(tree, "opt/network-mapper/NetworkMapper"), 0o755)
    os.makedirs(os.path.join(tree, "usr/bin"))
    os.symlink("/opt/network-mapper/NetworkMapper", os.path.join(tree, "usr/bin/network-mapper"))
    _write(os.path.join(tree, "usr/share/applications/%s.desktop" % APP_ID),
           DESKTOP.format(exec="/opt/network-mapper/NetworkMapper"))
    _icon(os.path.join(tree, "usr/share/icons/hicolor/256x256/apps/network-mapper.png"))
    _write(os.path.join(tree, "usr/share/mime/packages/network-mapper.xml"), MIME)
    _write(os.path.join(tree, "usr/share/metainfo/%s.metainfo.xml" % APP_ID),
           METAINFO.format(app_id=APP_ID, version=__version__, date=_release_date()))
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, files in os.walk(tree)
               for f in files if not os.path.islink(os.path.join(d, f))) // 1024
    _write(os.path.join(tree, "DEBIAN/control"), (
        "Package: network-mapper\n"
        "Version: %s\n"
        "Architecture: %s\n"
        "Maintainer: Network Mapper\n"
        "Installed-Size: %d\n"
        "Section: sound\n"
        "Priority: optional\n"
        "Homepage: https://github.com/bacoj913/Network-Mapper\n"
        "Description: Map Dante and Milan / AVB audio networks\n"
        " Devices, switches, VLANs, flows and clocks of an audio network, with the\n"
        " problems found, on one map.\n") % (__version__, arch(), size))
    # The applications menu and its icons pick the new entry up.
    _write(os.path.join(tree, "DEBIAN/postinst"),
           "#!/bin/sh\nset -e\n"
           "command -v update-desktop-database >/dev/null && "
           "update-desktop-database -q /usr/share/applications || true\n"
           "command -v gtk-update-icon-cache >/dev/null && "
           "gtk-update-icon-cache -q /usr/share/icons/hicolor || true\n"
           "command -v update-mime-database >/dev/null && "
           "update-mime-database /usr/share/mime || true\n", 0o755)
    for d, dirs, _ in os.walk(tree):
        for x in dirs:
            os.chmod(os.path.join(d, x), 0o755)
    target = os.path.join(out, name)
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", tree, target], check=True)
    shutil.rmtree(tree)
    return target


def appdir(out):
    """Build NetworkMapper.AppDir in `out` (for appimagetool); returns its path."""
    tree = os.path.join(out, "NetworkMapper.AppDir")
    shutil.rmtree(tree, ignore_errors=True)
    _copy(BINARY, os.path.join(tree, "usr/bin/NetworkMapper"), 0o755)
    _write(os.path.join(tree, "AppRun"),
           '#!/bin/sh\nHERE="$(dirname "$(readlink -f "$0")")"\n'
           'exec "$HERE/usr/bin/NetworkMapper" "$@"\n', 0o755)
    # (at the top for appimagetool, and where AppStream's check looks for it)
    for path in ("%s.desktop", "usr/share/applications/%s.desktop"):
        _write(os.path.join(tree, path % APP_ID), DESKTOP.format(exec="NetworkMapper"))
    _icon(os.path.join(tree, "network-mapper.png"))
    _icon(os.path.join(tree, ".DirIcon"))
    _write(os.path.join(tree, "usr/share/metainfo/%s.appdata.xml" % APP_ID),
           METAINFO.format(app_id=APP_ID, version=__version__, date=_release_date()))
    return tree


def main(argv):
    if len(argv) != 3 or argv[1] not in ("deb", "appdir"):
        print(__doc__)
        return 2
    if not os.path.exists(BINARY):
        print("Build the app first: pyinstaller packaging/network_mapper.spec (%s is missing)"
              % BINARY)
        return 1
    os.makedirs(argv[2], exist_ok=True)
    print((deb if argv[1] == "deb" else appdir)(argv[2]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
