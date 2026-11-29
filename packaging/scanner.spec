# PyInstaller spec: windowed (no console) one-folder build.
# Build from the repo root:  pyinstaller packaging/scanner.spec --noconfirm

from pathlib import Path

ROOT = Path(SPECPATH).parent

EXCLUDES = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuick3D",
    "PySide6.QtMultimedia", "PySide6.QtBluetooth", "PySide6.QtPositioning", "PySide6.QtSql",
    "PySide6.QtDesigner", "PySide6.QtPdf", "PySide6.QtSerialPort", "tkinter", "pytest",
]

a = Analysis(
    [str(ROOT / "app" / "main.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "assets" / "icons" / "app.ico"), "assets/icons")],
    hiddenimports=["PySide6.QtCharts"],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="WoW AH Scanner",
    icon=str(ROOT / "assets" / "icons" / "app.ico"),
    console=False,          # no terminal window
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="WoW AH Scanner", upx=False)
