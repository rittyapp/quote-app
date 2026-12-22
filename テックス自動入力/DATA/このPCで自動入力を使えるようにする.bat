@echo off
rem Register techsinput:// for this Windows user (no admin needed). After this, the quote app button runs TechsInput.exe on this PC.
start "" "%~dp0bin\TechsInput\TechsInput.exe" --register
