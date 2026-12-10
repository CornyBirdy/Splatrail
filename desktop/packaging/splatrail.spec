# PyInstaller spec for the portable Windows build:  pyinstaller packaging/splatrail.spec
# One folder (Splatrail.exe + _internal), no console window. The same exe runs jobs with --worker.
from pathlib import Path

HERE = Path(SPECPATH).resolve().parent  # desktop/

a = Analysis(
    [str(HERE / "splatrail_app.py")],
    pathex=[str(HERE)],
    datas=[
        (str(HERE / "splatrail" / "viewer"), "splatrail/viewer"),
        (str(HERE / "splatrail" / "icon.png"), "splatrail"),
    ],
    hiddenimports=["PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineCore", "PySide6.QtWebChannel",
                   "PySide6.QtNetwork", "PySide6.QtPrintSupport", "fetch_vendor"],
    excludes=["tkinter", "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DExtras", "PySide6.QtQuick3D",
              "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtGraphs",
              "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtSensors", "PySide6.QtSerialPort",
              "PySide6.QtTextToSpeech", "PySide6.QtLocation", "PySide6.QtPdf", "PySide6.QtDesigner"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Splatrail",
    icon=str(HERE / "splatrail" / "icon.ico"),
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Splatrail", upx=False)
