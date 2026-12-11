@echo off
rem Builds dist\LokyForDeploy.exe. Run from this folder.
setlocal
if not exist .venv (
  py -3 -m venv .venv || goto :error
)
.venv\Scripts\python.exe -m pip install -q -r requirements-build.txt || goto :error
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean LokyForDeploy.spec || goto :error
echo.
echo Built dist\LokyForDeploy.exe
exit /b 0
:error
echo Build failed.
exit /b 1
