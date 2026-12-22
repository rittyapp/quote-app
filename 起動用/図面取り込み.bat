@echo off
setlocal
rem Drawing import. ASCII only; absolute paths so it works on a UNC path.
set "HERE=%~dp0..\"
pushd "%HERE%" 2>nul
call "%HERE%tools\find_python.bat"
if not defined PYEXE (
  echo [!] Python not found on this PC.
  goto END
)
"%PYEXE%" "%HERE%run.py" ingest
"%PYEXE%" "%HERE%run.py" todo
:END
popd 2>nul
pause
