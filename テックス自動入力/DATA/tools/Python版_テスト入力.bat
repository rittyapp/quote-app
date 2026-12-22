@echo off
chcp 65001 >nul
rem Test run with Python using DATA\tools\test_input instead of the real input folder.
pushd "%~dp0.."
rem 2026-12-20: use the portable Python made by the setup (..\..\tools\find_python.bat) first
set "PYEXE="
if exist "%~dp0..\..\..\tools\find_python.bat" call "%~dp0..\..\..\tools\find_python.bat"
set "PIPU=--user"
if defined PYEXE (set PY="%PYEXE%") else (set "PY=python")
if not defined PYEXE where py >nul 2>nul && set "PY=py -3"
if defined PYEXE echo "%PYEXE%" | find /i "\runtime\" >nul && set "PIPU="
%PY% app\main.py --input "%CD%\tools\test_input"
popd
