@echo off
rem Rebuilds the app in the dist folder. NAME decides which build it is:
rem a name containing "-dev" is the dev build (own data, port and notifications); "NCLTT" is the real one.
rem Only needed if the code changes. Requires Python 3 on THIS machine (not on users' machines).
cd /d "%~dp0"
rem   build_exe.bat          -> dist\NCLTT-dev.exe (dev build)
rem   build_exe.bat NCLTT    -> dist\NCLTT.exe (the real app)
set NAME=NCLTT-dev
if not "%~1"=="" set NAME=%~1
set VER=version_info_dev.txt
if /i "%NAME%"=="NCLTT" set VER=version_info.txt
if not exist .buildenv\Scripts\python.exe (
  python -m venv .buildenv || goto :err
  .buildenv\Scripts\python.exe -m pip install --quiet pyinstaller pystray pillow || goto :err
)
rem pypdf reads the cause-list PDFs (added in v1.13; installs into older build folders too)
.buildenv\Scripts\python.exe -m pip install --quiet pypdf || goto :err
.buildenv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "%NAME%" --icon app.ico --version-file %VER% ^
  --add-data "ui.html;." --add-data "app.ico;." --add-data "court_tracker.png;." --add-data "make_shortcut.ps1;." --hidden-import pystray._win32 ncltt.py || goto :err
echo.
echo Built: dist\%NAME%.exe
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
