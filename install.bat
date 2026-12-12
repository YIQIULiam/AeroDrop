@echo off
setlocal DisableDelayedExpansion
set "PYTHONUTF8=1"
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" goto verify
if exist ".venv" goto badenv
py -3 -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
if errorlevel 1 goto try_python
py -3 -m venv ".venv"
goto created
:try_python
python -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
if errorlevel 1 goto nopython
python -m venv ".venv"
:created
if errorlevel 1 goto failed
:verify
".venv\Scripts\python.exe" -I -c "import sys; from pathlib import Path; sys.exit(not (sys.version_info >= (3,10) and sys.prefix != sys.base_prefix and Path(sys.prefix).samefile('.venv')))"
if errorlevel 1 goto badenv
".venv\Scripts\python.exe" -I -m pip install .
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -I -c "import aerodrop.app, aerodrop.desktop, webview, qrcode"
if errorlevel 1 goto failed
powershell -NoProfile -NonInteractive -Command "$d=(Get-Location).Path; $link=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'AeroDrop.lnk')); $link.TargetPath=(Join-Path $d '.venv\Scripts\pythonw.exe'); $link.Arguments='-I -m aerodrop'; $link.WorkingDirectory=$d; $link.Description='AeroDrop'; $link.Save()"
if errorlevel 1 echo The optional shortcut could not be created. The .bat launcher is available.
echo AeroDrop is ready. Double-click the AeroDrop launcher.
popd
pause
exit /b 0
:nopython
echo Install Python 3.10 or later and run this installer again.
goto failed
:badenv
echo This .venv is not a usable local Python 3.10+ environment.
echo Rename it to keep it, then run this installer again.
:failed
echo AeroDrop was not installed. See the message above.
popd
pause
exit /b 1
