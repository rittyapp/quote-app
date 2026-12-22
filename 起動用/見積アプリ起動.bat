@echo off
setlocal
rem Quote app launcher. ASCII only (no Japanese) so that any console code page reads it correctly.
rem All paths are absolute from this file's folder, so it works even when started on a UNC path (\\server\share).
set "HERE=%~dp0..\"
pushd "%HERE%" 2>nul
call "%HERE%tools\find_python.bat"
if not defined PYEXE (
  echo [!] Python not found on this PC. Looking for the quote app on another PC...
  goto REMOTE
)
"%PYEXE%" "%HERE%app.py"
if errorlevel 1 (
  echo.
  echo [!] The quote app could not start on this PC. Looking for the quote app on another PC...
  goto REMOTE
)
goto END

:REMOTE
powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%tools\connect_server.ps1"
if errorlevel 1 (
  echo.
  echo     To use it on this PC, run the setup .bat in the same folder.
)

:END
popd 2>nul
pause
