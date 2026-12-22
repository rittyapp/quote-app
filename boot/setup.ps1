# 見積アプリの初期設定を始める(2026-12-19)。PowerShell に次の1行を貼り付けて Enter:
#   irm https://raw.githubusercontent.com/rittyapp/quote-app/main/boot/setup.ps1 | iex
# ブラウザで bat をダウンロードすると Smart App Control が「危険なファイル拡張子」で止めるため、ファイルを落とさずに始める入口。
$boot = Join-Path $env:LOCALAPPDATA "MitsumoriSetup\boot"
Write-Host ""
Write-Host "==== 見積アプリの初期設定の部品を GitHub から取ってきます ====" -ForegroundColor Cyan
if (Test-Path -LiteralPath $boot) { Remove-Item -LiteralPath $boot -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force -Path $boot | Out-Null
& "$env:SystemRoot\System32\curl.exe" -L --fail --retry 5 --progress-bar -o "$boot\main.zip" "https://github.com/rittyapp/quote-app/archive/refs/heads/main.zip"
if ($LASTEXITCODE -ne 0) {
  Write-Host "[!] 取ってこられませんでした。インターネットと、ブラウザで https://github.com/rittyapp/quote-app が開けるか確かめてください" -ForegroundColor Red
  return
}
& "$env:SystemRoot\System32\tar.exe" -xf "$boot\main.zip" -C $boot
$gui = Get-ChildItem -LiteralPath $boot -Recurse -Filter "setup_gui.ps1" | Select-Object -First 1
if (-not $gui) { Write-Host "[!] 展開できませんでした。ウイルス対策ソフトが止めていないか確かめてください" -ForegroundColor Red; return }
Write-Host "初期設定の画面を開きます(別の窓で開きます)…" -ForegroundColor Green
Start-Process powershell -ArgumentList "-NoProfile -ExecutionPolicy Bypass -STA -File `"$($gui.FullName)`" -Fresh"
