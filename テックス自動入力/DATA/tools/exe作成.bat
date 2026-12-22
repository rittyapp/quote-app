@echo off
chcp 65001 >nul
rem Build TechsInput.exe (PyInstaller) into DATA\bin\TechsInput.
rem Needs Python only on the PC that builds. Other PCs just run the exe.
rem 2026-10-29: --exclude-module numpy (not used; makes the exe smaller and faster to start from the NAS), writes build.txt
rem 2026-10-27: build in local TEMP, then robocopy to bin (direct build to NAS failed: path not found)
pushd "%~dp0.."
set "D=%CD%"
rem 2026-12-20: use the portable Python made by the setup (..\..\tools\find_python.bat) first
set "PYEXE="
if exist "%D%\..\..\tools\find_python.bat" call "%D%\..\..\tools\find_python.bat"
set "PIPU=--user"
if defined PYEXE (set PY="%PYEXE%") else (set "PY=python")
if not defined PYEXE where py >nul 2>nul && set "PY=py -3"
if defined PYEXE echo "%PYEXE%" | find /i "\runtime\" >nul && set "PIPU="
echo [1/4] pip install pyinstaller pywinauto pillow
%PY% -m pip install %PIPU% --upgrade pyinstaller pywinauto pillow
if errorlevel 1 goto fail
echo [2/4] PyInstaller build (takes 1-3 min)
set "W=%TEMP%\TechsInput_build"
set "OUT=%TEMP%\TechsInput_dist"
if exist "%OUT%" rmdir /s /q "%OUT%"
%PY% -m PyInstaller --noconfirm --clean --onedir --windowed --exclude-module numpy --name TechsInput --distpath "%OUT%" --workpath "%W%" --specpath "%W%" --paths "%D%\app" --hidden-import pywinauto.keyboard --hidden-import pywinauto.mouse --hidden-import pywinauto.controls.hwndwrapper --hidden-import guard --hidden-import remote --collect-submodules comtypes "%D%\app\main.py"
if errorlevel 1 goto fail
echo [3/4] copy to %D%\bin\TechsInput
tasklist /fi "imagename eq TechsInput.exe" | find /i "TechsInput.exe" >nul && (echo TechsInput.exe is running. Close it, then press any key & pause)
robocopy "%OUT%\TechsInput" "%D%\bin\TechsInput" /MIR /R:3 /W:2 /NFL /NDL /NP
if errorlevel 8 goto fail
rem build.txt: the quote app copies the exe to the local PC only when this file exists (exe reads TECHSINPUT_DATA)
>"%D%\bin\TechsInput\build.txt" echo built %DATE% %TIME% on %COMPUTERNAME% / supports TECHSINPUT_DATA, --file, --result, --url, --register
echo [4/4] self test
"%D%\bin\TechsInput\TechsInput.exe" --selftest
type "%D%\logs\selftest.txt"
echo.
echo Done: %D%\bin\TechsInput\TechsInput.exe
popd
pause
exit /b 0
:fail
echo BUILD FAILED
popd
pause
exit /b 1
