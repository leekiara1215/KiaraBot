"""Build and verify the drag-to-install Finder volume using the pinned build tools."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from dmgbuild import build_dmg
from ds_store import DSStore
from mac_alias import Alias

BACKGROUND = Path(__file__).with_name("assets") / "install-background.png"
WINDOW = (800, 432)


def verify_installer(dmg, app_name, locations):
    """Mount read-only so verification checks the distributable, including the Finder metadata."""
    with tempfile.TemporaryDirectory(prefix="kiarabot-dmg-check-") as directory:
        mount = Path(directory)
        subprocess.run(
            ["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg],
            check=True, stdout=subprocess.DEVNULL,
        )
        try:
            if os.readlink(mount / "Applications") != "/Applications":
                raise RuntimeError("DMG Applications shortcut points to the wrong destination")
            subprocess.run(
                ["/usr/bin/codesign", "--verify", "--deep", "--strict", mount / app_name], check=True,
            )
            if (mount / "使用说明").exists():
                raise RuntimeError("DMG root must contain only the two installation targets")
            for filename in ("使用说明.md", "QQ组件说明.md"):
                if not (mount / app_name / "Contents/Resources/使用说明" / filename).is_file():
                    raise RuntimeError("App bundle is missing " + filename)
            with DSStore.open(str(mount / ".DS_Store"), "r") as layout:
                icon_view = layout["."]["icvp"]
                if layout["."]["icvl"] != (b"type", b"icnv") or icon_view["backgroundType"] != 2:
                    raise RuntimeError("DMG Finder icon view or background is missing")
                alias = Alias.from_bytes(icon_view["backgroundImageAlias"])
                if alias.target.filename != ".background.tiff" or not (mount / alias.target.filename).is_file():
                    raise RuntimeError("DMG Finder background does not resolve to its bundled Retina artwork")
                for name, position in locations.items():
                    if layout[name]["Iloc"] != position:
                        raise RuntimeError("DMG Finder icon is out of position: " + name)
        finally:
            subprocess.run(
                ["/usr/bin/hdiutil", "detach", mount], check=True, stdout=subprocess.DEVNULL,
            )


def make_installer(source, dmg, app_name):
    locations = {app_name: (220, 216), "Applications": (580, 216)}
    build_dmg(
        str(dmg), "KiaraBot Beta",
        settings={
            "format": "UDZO",
            "filesystem": "APFS",
            "files": [str(source / app_name)],
            "symlinks": {"Applications": "/Applications"},
            "icon_locations": locations,
            "window_rect": ((150, 150), WINDOW),
            "background": str(BACKGROUND),
            "icon_size": 96,
            "text_size": 13,
            "grid_spacing": 80,
        },
    )
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", dmg], check=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", dmg], check=True)
    subprocess.run(["/usr/bin/hdiutil", "verify", dmg], check=True)
    verify_installer(dmg, app_name, locations)


if __name__ == "__main__":
    source_path, dmg_path, application = sys.argv[1:]
    make_installer(Path(source_path), Path(dmg_path), application)
