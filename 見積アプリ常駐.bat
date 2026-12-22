@echo off
setlocal
rem Quote app in the task tray (no black window). ASCII only.
rem Exit = right-click the tray icon -> exit. Double-click the icon = open the app.
set "HERE=%~dp0"
if not exist "%HERE%app.py" if exist "%HERE%..\app.py" set "HERE=%~dp0..\"
cd /d "%USERPROFILE%"
call "%HERE%tools\find_python.bat"
if not defined PYEXE (
  echo [!] Python not found on this PC. Run the setup .bat in this folder.
  pause
  exit /b 1
)
"%PYEXE%" -c "import pystray, PIL" >nul 2>nul
if errorlevel 1 (
  echo Installing the tray icon library: pystray, pillow ...
  "%PYEXE%" -m pip install pystray pillow
)
rem conhost = the classic console window (it can be hidden; Windows Terminal cannot)
start "QuoteApp" /min "%SystemRoot%\System32\conhost.exe" "%PYEXE%" "%HERE%app.py" --tray
exit /b 0
