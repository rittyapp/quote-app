@echo off
chcp 65001 >nul
rem Works from a NAS path (\\server\share) too: pushd maps a temporary drive.
pushd "%~dp0"
set "D="
if exist "app\main.py" set "D=%CD%"
if not defined D if exist "..\DATA\app\main.py" set "D=%CD%\..\DATA"
if not defined D if exist "DATA\app\main.py" set "D=%CD%\DATA"
if not defined D goto nodata
set "EXE=%D%\bin\TechsInput\TechsInput.exe"
if exist "%EXE%" goto runexe
rem --- no exe yet: run with Python ---
rem 2026-12-20: use the portable Python made by the setup (..\..\tools\find_python.bat) first
set "PYEXE="
if exist "%D%\..\..\tools\find_python.bat" call "%D%\..\..\tools\find_python.bat"
set "PIPU=--user"
if defined PYEXE (set PY="%PYEXE%") else (set "PY=python")
if not defined PYEXE where py >nul 2>nul && set "PY=py -3"
if defined PYEXE echo "%PYEXE%" | find /i "\runtime\" >nul && set "PIPU="
%PY% -c "import pywinauto, PIL" >nul 2>nul
if errorlevel 1 %PY% -m pip install %PIPU% -r "%D%\app\requirements.txt"
%PY% "%D%\app\main.py" --menu %*
goto done
:runexe
"%EXE%" --menu %*
goto done
:nodata
echo DATA folder not found.
popd
pause
exit /b 1
:done
set "RC=%ERRORLEVEL%"
popd
if "%RC%"=="1" pause
if "%RC%"=="9009" (echo Python is not installed and the exe has not been built. & pause)
exit /b %RC%
