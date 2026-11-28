# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 打包配置（成员 E）。

    python -m PyInstaller build/zhiyuan.spec --noconfirm --clean

要点：
* ``onedir`` 而不是 ``onefile``：启动不解压、杀软误报少、路径短。
* 只带 config、qss、演示文档；模型/向量文件/知识库一律外置。
* 排除 tkinter、QtWebEngine、QtQuick、Qt3D 等未使用的 Qt 模块，产物约 140–160 MB。
* 入口是 ``build/entry.py``，它会 import 包内的 ``main``；``pathex`` 指向包父目录。
"""

from pathlib import Path

PACKAGE_ROOT = Path(SPECPATH).resolve().parent             # .../zhiyuan_rag
PROJECT_ROOT = PACKAGE_ROOT.parent                          # .../python-知源

datas = [
    (str(PACKAGE_ROOT / "config"), "config"),
    (str(PACKAGE_ROOT / "ui" / "workspace.qss"), "ui"),
    (str(PACKAGE_ROOT / "ui" / "demo_notice.md"), "ui"),
]

excludes = [
    "tkinter", "_tkinter", "test", "unittest", "pydoc_data",
    "matplotlib.tests", "numpy.tests", "pandas.tests",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick", "PySide6.QtQuick3D", "PySide6.QtQml", "PySide6.QtQuickWidgets",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DAnimation", "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtBluetooth",
    "PySide6.QtPositioning", "PySide6.QtSerialPort", "PySide6.QtSql", "PySide6.QtTest",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtOpenGL", "PySide6.QtPdf",
]

hiddenimports = [
    "zhiyuan_rag.infra.config",
    "zhiyuan_rag.infra.logger",
    "zhiyuan_rag.infra.telemetry",
    "zhiyuan_rag.infra.resource",
    "zhiyuan_rag.ui.diagnostics_dialog",
]

a = Analysis(
    [str(Path(SPECPATH) / "entry.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="zhiyuan",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(Path(SPECPATH) / "version_info.txt") if (Path(SPECPATH) / "version_info.txt").exists() else None,
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="zhiyuan",
)
