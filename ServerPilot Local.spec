# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

root = Path(SPECPATH)

a = Analysis(
    [str(root / "run_serverpilot.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / "assets" / "serverpilot_server.icns"), "assets"),
        (str(root / "assets" / "icons"), "assets/icons"),
    ],
    hiddenimports=[
        "serverpilot_local.core.detector",
        "serverpilot_local.core.import_planner",
        "serverpilot_local.core.build_runner",
        "serverpilot_local.core.manager",
        "serverpilot_local.core.change_tracker",
        "serverpilot_local.core.analysis_cache",
        "serverpilot_local.core.lan_exposure",
        "serverpilot_local.core.models",
        "serverpilot_local.core.networking",
        "serverpilot_local.core.project_analyzer",
        "serverpilot_local.core.launch_diagnostics",
        "serverpilot_local.core.remote_share",
        "serverpilot_local.core.store",
        "serverpilot_local.codex_bridge",
        "serverpilot_local.codex_cli",
        "serverpilot_local.codex_protocol",
        "serverpilot_local.ui.components",
        "serverpilot_local.ui.icons",
        "serverpilot_local.ui.main_window",
        "serverpilot_local.ui.menu_bar",
        "serverpilot_local.ui.styles",
        "qrcode",
        "qrcode.image.pil",
        "PIL.Image",
        "PIL.ImageDraw",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtWebEngineCore"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ServerPilot Local",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    argv_emulation=False,
    target_arch="arm64",
    codesign_identity=None,
    entitlements_file=None,
    icon=str(root / "assets" / "serverpilot_server.icns"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="ServerPilot Local",
)
app = BUNDLE(
    coll,
    name="ServerPilot Local.app",
    icon=str(root / "assets" / "serverpilot_server.icns"),
    bundle_identifier="local.serverpilot.app",
    info_plist={
        "CFBundleDisplayName": "ServerPilot Local",
        "CFBundleName": "ServerPilot Local",
        "CFBundleShortVersionString": "1.12.1",
        "CFBundleVersion": "42",
        "LSApplicationCategoryType": "public.app-category.developer-tools",
        "LSBackgroundOnly": False,
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "Copyright 2026 ServerPilot Local",
        "NSDocumentsFolderUsageDescription": "ServerPilot accède uniquement aux dossiers de projets que vous choisissez.",
        "NSDownloadsFolderUsageDescription": "ServerPilot peut ouvrir un projet choisi dans votre dossier Téléchargements.",
        "NSLocalNetworkUsageDescription": "ServerPilot peut partager temporairement un apercu avec les appareils de votre reseau local.",
    },
)
