@echo off
rem 見積アプリの起動。ショートカットからでも、NAS(\\サーバー\共有\...)に置いても動くように pushd を使う
rem この PC で起動できない時(Python が無い・部品が足りない)は、ほかの PC で動いている見積アプリに自動でつなぐ(server.json)
pushd "%~dp0"
rem セットアップ フォルダ等に置かれた時は、app.py のある1つ上で起動する
if not exist "app.py" if exist "..\app.py" cd ..
set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY ( where py >nul 2>nul && set "PY=py -3" )
if not defined PY (
  echo [!] この PC には Python が見つかりません。ほかの PC で動いている見積アプリを探します...
  goto REMOTE
)
%PY% app.py
if errorlevel 1 (
  echo.
  echo [!] この PC では見積アプリが起動できませんでした。ほかの PC で動いている見積アプリを探します...
  goto REMOTE
)
goto END

:REMOTE
powershell -NoProfile -ExecutionPolicy Bypass -File "tools\connect_server.ps1"
if errorlevel 1 (
  echo.
  echo     この PC で使えるようにするには、同じフォルダの「Pythonの準備.bat」を実行してください。
)

:END
popd
pause
