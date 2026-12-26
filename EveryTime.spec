"""Run with PyInstaller from this directory. No database, credentials or settings."""
from importlib.metadata import distribution
from pathlib import Path
import sys

root = Path(SPECPATH)
licenses = [(str(Path(sys.base_prefix) / "LICENSE.txt"), "licenses/python")]
for name in ("PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6",
             "PySide6-Fluent-Widgets", "PySideSix-Frameless-Window", "darkdetect", "pywin32", "cryptography", "cffi"):
    package = distribution(name)
    for entry in package.files or []:
        if ".dist-info/" in str(entry) and "licen" in str(entry).lower():
            licenses.append((str(package.locate_file(entry)), "licenses/" + name + "/" +
                             str(Path(str(entry).split(".dist-info/")[1]).parent)))

app = Analysis([str(root / "app.py")], datas=licenses,
               excludes=["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
                         "PySide6.QtWebEngineQuick", "PySide6.QtPdf", "PySide6.QtPdfWidgets",
                         "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "tkinter"])
bridge = Analysis([str(root / "report_bridge.py")], excludes=["PySide6", "tkinter"])

def launcher(analysis, name, console):
    return EXE(PYZ(analysis.pure), analysis.scripts, [], name=name, exclude_binaries=True,
               console=console, icon=str(root / "everytime.ico"), upx=False)

main = launcher(app, "EveryTime", False)
helper = launcher(bridge, "EveryTimeReport", True)
bundle = COLLECT(main, helper, app.binaries, bridge.binaries, app.datas, bridge.datas,
                 name="EveryTime", upx=False)
up = Analysis([str(root / "install_update.py")], excludes=["PySide6", "tkinter"])
updater = EXE(PYZ(up.pure), up.scripts, up.binaries, up.datas, [], name="EveryTimeUpdate",
              console=False, icon=str(root / "everytime.ico"), upx=False)
