@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\AeroDrop.exe" goto missing
start "" ".venv\Scripts\pythonw.exe" -I -m aerodrop
if errorlevel 1 goto failed
popd
exit /b 0
:missing
echo Double-click install.bat first.
:failed
popd
pause
exit /b 1
