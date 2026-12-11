# PyInstaller build for LokyForDeploy: one windowed .exe with the icon and CustomTkinter's theme files.
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = collect_data_files("customtkinter") + [("lokyfordeploy/assets", "lokyfordeploy/assets")]
hiddenimports = collect_submodules("keyring.backends") + ["win32ctypes.core"]

a = Analysis(
    ["run.py"],
    pathex=["."],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["webview", "matplotlib", "numpy", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="LokyForDeploy",
    icon="lokyfordeploy/assets/icon.ico",
    console=False,
    upx=False,
)
