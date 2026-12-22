@echo off
rem Sets PYEXE to the python.exe the quote app should use. ASCII only. (2026-12-19)
rem Order: portable Python made by the setup ([6]DATA\runtime\python, older: ..\runtime) -> py launcher -> python (never the Microsoft Store alias)
set "PYEXE="
for %%P in ("%~dp0..\runtime\python\tools\python.exe" "%~dp0..\..\runtime\python\tools\python.exe" "%~dp0..\..\runtime\python\python.exe") do if not defined PYEXE if exist "%%~fP" set "PYEXE=%%~fP"
if defined PYEXE goto :eof
for /f "usebackq delims=" %%i in (`py -3 -c "import sys;print(sys.executable)" 2^>nul`) do set "PYEXE=%%i"
if defined PYEXE goto :eof
for /f "usebackq delims=" %%i in (`python -c "import sys;print(sys.executable)" 2^>nul`) do set "PYEXE=%%i"
goto :eof
