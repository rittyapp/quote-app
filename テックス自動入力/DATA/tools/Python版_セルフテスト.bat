@echo off
chcp 65001 >nul
rem Run the same program with Python instead of the exe (for testing).
pushd "%~dp0.."
rem 2026-12-20: use the portable Python made by the setup (..\..\tools\find_python.bat) first
set "PYEXE="
if exist "%~dp0..\..\..\tools\find_python.bat" call "%~dp0..\..\..\tools\find_python.bat"
set "PIPU=--user"
if defined PYEXE (set PY="%PYEXE%") else (set "PY=python")
if not defined PYEXE where py >nul 2>nul && set "PY=py -3"
if defined PYEXE echo "%PYEXE%" | find /i "\runtime\" >nul && set "PIPU="
%PY% app\main.py --selftest
echo exit code %ERRORLEVEL%
type logs\selftest.txt 2>nul
popd
