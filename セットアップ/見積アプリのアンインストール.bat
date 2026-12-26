@echo off
setlocal
rem ============================================================
rem  見積アプリのアンインストール.bat  見積アプリを終了させて、「自動見積もり作成」フォルダを消す(2026-12-26)
rem   - 消す前に、消す場所を見せて確かめる。「いいえ」なら何もしない
rem   - 図面・見積はごみ箱へ入れる(空にするまでは戻せる)。プログラムの部品(runtime)はそのまま消す
rem   - NAS などネットワークのフォルダは消さない
rem ============================================================
if /i "%~1"=="/run" goto RUN
rem 消すフォルダの中から開かれても動くように、自分の写しを一時フォルダに置いて、そちらで動かす
copy /y "%~f0" "%TEMP%\mitsumori_uninstall.bat" >nul
if errorlevel 1 goto NG
start "見積アプリのアンインストール" /d "%TEMP%" cmd /c ""%TEMP%\mitsumori_uninstall.bat" /run"
exit /b 0

:RUN
set "SELF=%~f0"
echo 見積アプリのアンインストール
echo.
powershell -NoProfile -ExecutionPolicy Bypass -STA -Command "$t=[IO.File]::ReadAllText($env:SELF,[Text.Encoding]::GetEncoding(932)); Invoke-Expression $t.Substring($t.LastIndexOf('#PS'+'#')+4)"
exit /b 0

:NG
echo [!] 準備ができませんでした。zip を展開してから、もう一度開いてください。
pause
exit /b 1

#PS#
$ErrorActionPreference = "Continue"
$App = "見積アプリのアンインストール"
$Log = Join-Path ([IO.Path]::GetTempPath()) "mitsumori_uninstall.log"
function Say([string]$t) { Write-Host $t; try { Add-Content -LiteralPath $Log -Value ((Get-Date -Format "yyyy/MM/dd HH:mm:ss") + " " + $t) -Encoding UTF8 } catch { } }
function Box([string]$t, [string]$btn = "OK", [string]$icon = "Information") {
  $f = New-Object System.Windows.Forms.Form; $f.TopMost = $true
  $r = [System.Windows.Forms.MessageBox]::Show($f, $t, $App, $btn, $icon, $(if ($btn -eq "YesNo") { "Button2" } else { "Button1" })); $f.Dispose(); return [string]$r
}
function Is-Net([string]$p) {
  if ($p.StartsWith("\\")) { return $true }
  try { return (New-Object System.IO.DriveInfo($p.Substring(0, 1))).DriveType -ne "Fixed" } catch { return $true }
}
function Is-Base([string]$b) {
  # 見積アプリのフォルダに間違いないか(名前だけでは消さない)
  if (-not $b -or $b.TrimEnd("\").Length -le 3) { return $false }
  # 4つのファイルが全部ある時だけ「正しい」。調べられない・エラーの時は「違う」(消さない側に倒す)
  $ok = 0
  try { foreach ($x in @("app.py", "run.py", "src/quote/store.py", "セットアップ/runtime.json")) { if ([IO.File]::Exists([IO.Path]::Combine($b, "【6】DATA", $x))) { $ok++ } } } catch { return $false }
  return ($ok -eq 4)
}
function Find-Base {
  # 初期設定が入れる3つの場所と、自動起動に書いてある場所(フォルダを動かした時)
  $c = @()
  if (Test-Path -LiteralPath $StartBat) {
    $m = [regex]::Match([IO.File]::ReadAllText($StartBat, [Text.Encoding]::GetEncoding(932)), '"(.+?)\\【6】DATA\\')
    if ($m.Success) { $c += $m.Groups[1].Value }
  }
  $c += (Join-Path $Desk "自動見積もり作成"); $c += (Join-Path $env:USERPROFILE "自動見積もり作成"); $c += "C:\自動見積もり作成"
  return @($c | Select-Object -Unique | Where-Object { (Is-Base $_) -and -not (Is-Net $_) })
}
function Ask-App([int]$port) {
  try {
    $q = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$port/api/ping"); $q.Proxy = $null; $q.Timeout = 3000
    $s = $q.GetResponse(); try { $r = New-Object System.IO.StreamReader($s.GetResponseStream(), [Text.Encoding]::UTF8); $j = $r.ReadToEnd() | ConvertFrom-Json } finally { $s.Close() }
    if ($j.app -eq "auto-quote") { return $j }
  } catch { }
  return $null
}
function Same([string]$a, [string]$b) { return $a.TrimEnd("\", "/") -ieq $b.TrimEnd("\", "/") }
function Quit-App([string]$base) {
  # アプリの「終了」と同じ止め方。別のフォルダ(NAS など)の見積アプリには何もしない → 別のアプリがあれば $true
  $other = $false
  foreach ($p in 8765..8769) {
    $j = Ask-App $p
    if (-not $j) { continue }
    if (-not (Same ([string]$j.base) $base)) { $other = $true; continue }
    try {
      $q = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$p/api/server/quit"); $q.Proxy = $null; $q.Timeout = 10000; $q.Method = "POST"; $q.ContentType = "application/json"
      $b = [Text.Encoding]::UTF8.GetBytes("{}"); $q.ContentLength = $b.Length; $w = $q.GetRequestStream(); $w.Write($b, 0, $b.Length); $w.Close(); $q.GetResponse().Close()
      Say "見積アプリに終了を伝えました"
    } catch { Say "終了を伝えられなかったので、直接止めます" }
  }
  return $other
}
function Get-Mine([string]$base) {
  # このフォルダの中のプログラムと、このフォルダのアプリを動かしている物だけ(メモ帳や Excel は止めない)
  $d = $base.TrimEnd("\") + "\"
  $names = @("python.exe", "pythonw.exe", "cmd.exe", "conhost.exe", "powershell.exe", "opencode.exe", "node.exe", "git.exe", "TechsInput.exe")
  return @(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and (([string]$_.ExecutablePath).StartsWith($d, "OrdinalIgnoreCase") -or ($names -contains $_.Name -and ([string]$_.CommandLine).IndexOf($d, [StringComparison]::OrdinalIgnoreCase) -ge 0)) })
}
function Stop-Mine([string]$base) {
  for ($i = 0; $i -lt 10; $i++) { if (-not @(Get-Mine $base).Count) { return $true }; Start-Sleep -Seconds 1 }
  for ($i = 0; $i -lt 5; $i++) {
    foreach ($x in (Get-Mine $base)) { Say "止めます: $($x.Name) ($($x.ProcessId))"; Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    if (-not @(Get-Mine $base).Count) { return $true }
  }
  return $false
}
function Test-Free([string]$base) {
  # 中のファイルが開かれたままだと名前を変えられない。先に確かめて、だめなら何も消さない
  $t = $base.TrimEnd("\") + "_確認中"
  try { [IO.Directory]::Move($base, $t) } catch { return $false }
  for ($i = 0; $i -lt 10; $i++) { try { [IO.Directory]::Move($t, $base); return $true } catch { Start-Sleep -Seconds 1 } }
  Say "[!] フォルダの名前を戻せませんでした: $t"
  return $false
}
function Remove-Now([string]$p) { & cmd.exe /d /c "rd /s /q `"\\?\$p`"" 2>$null }
function Move-ToBin([string]$p) { [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p, "OnlyErrorDialogs", "SendToRecycleBin") }
function Remove-Rest([string]$base, [bool]$other) {
  $prog = Join-Path $base "【6】DATA"
  if ((Test-Path -LiteralPath $StartBat) -and [IO.File]::ReadAllText($StartBat, [Text.Encoding]::GetEncoding(932)).Replace("/", "\").IndexOf($prog.Replace("/", "\"), [StringComparison]::OrdinalIgnoreCase) -ge 0) { Remove-Item -LiteralPath $StartBat -Force; Say "自動起動を消しました" }
  $lnk = Join-Path $Desk "自動見積もり作成.lnk"; if (Test-Path -LiteralPath $lnk) { Remove-Item -LiteralPath $lnk -Force }
  $url = Join-Path $Desk "自動見積もり（クライアント接続）.url"
  if ((Test-Path -LiteralPath $url) -and [IO.File]::ReadAllText($url) -match ("//(" + [regex]::Escape($env:COMPUTERNAME) + "|localhost|127\.0\.0\.1)[:/]")) { Remove-Item -LiteralPath $url -Force }
  if ($other) { Say "ほかの見積アプリがこの PC で動いているので、共通の設定は残します"; return }
  foreach ($d in @("自動見積もり", "MitsumoriSetup")) { $p = Join-Path $env:LOCALAPPDATA $d; if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue } }
  foreach ($k in @("自動見積もり-接続パスワードの鍵", "自動見積もり-白銅", "自動見積もり-シンクス")) { & cmdkey.exe "/delete:$k" 2>$null | Out-Null }
  Say "アプリの控えと、保存したパスワードを消しました"
  $n = @(Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -in @("見積アプリ(TCP 8765-8769)", "見積アプリ(UDP 8765 サーバー探し)") })
  if ($n.Count) {
    Say "ファイアウォールの許可を消します。確認の画面が出たら「はい」を押してください"
    $e = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes("Remove-NetFirewallRule -DisplayName '見積アプリ(TCP 8765-8769)','見積アプリ(UDP 8765 サーバー探し)' -ErrorAction SilentlyContinue"))
    try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "-NoProfile -EncodedCommand $e" } catch { Say "「いいえ」が押されたので、ファイアウォールの許可は残しました(アプリが無いので害はありません)" }
  }
}
function Main {
  Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName Microsoft.VisualBasic
  $list = @(Find-Base)
  if (-not $list.Count) { [void](Box "この PC には、見積アプリのフォルダが見つかりませんでした。`r`n何も消していません。`r`n`r`n(ネットワークのフォルダは対象にしません)"); return }
  foreach ($base in $list) {
    Say "見つけた場所: $base"
    $n = @(Get-ChildItem -LiteralPath $base -Recurse -File -Filter *.pdf -ErrorAction SilentlyContinue).Count
    $a = Box "見積アプリを終了させて、次のフォルダを消します。`r`n`r`n$base`r`n`r`n中の図面($n 個の PDF)・見積・設定も、全部いっしょに消えます。`r`n残したい物がある時は「いいえ」を押して、先に別の場所へ写してください。`r`n`r`n消してよいですか？" "YesNo" "Warning"
    if ($a -ne "Yes") { Say "やめました(何も消していません)"; continue }
    $other = Quit-App $base
    try { if (@(([IO.File]::ReadAllText((Join-Path $base "【6】DATA\セットアップ\runtime.json"), [Text.Encoding]::UTF8) | ConvertFrom-Json).dev_pcs) -contains $env:COMPUTERNAME.ToUpper()) { $other = $true } } catch { }      # 開発用の PC では、共通の設定を残す
    if (-not (Stop-Mine $base)) { [void](Box "見積アプリを終了できませんでした。何も消していません。`r`nPC を再起動してから、もう一度開いてください。" "OK" "Error"); continue }
    Say "見積アプリは止まっています"
    if (-not (Test-Free $base)) { [void](Box "フォルダの中のファイルが、ほかのソフトで開かれています。何も消していません。`r`nExcel・PDF・フォルダの画面を閉じてから、もう一度開いてください。`r`n`r`n$base" "OK" "Error"); continue }
    Say "消しています(数分かかることがあります)…"
    $rt = Join-Path $base "【6】DATA\runtime"
    if (Test-Path -LiteralPath $rt) { Remove-Now $rt }
    try { Move-ToBin $base } catch { Say ("エラー: " + $_.Exception.Message) }
    if (Test-Path -LiteralPath $base) { [void](Box "フォルダを全部は消せませんでした。`r`n開いているソフトを閉じてから、残ったフォルダを手で消してください。`r`n`r`n$base" "OK" "Error"); continue }
    Remove-Rest $base $other
    Say "終わりました"
    [void](Box "アンインストールが終わりました。`r`n`r`n図面・見積のフォルダは「ごみ箱」に入っています。間違えた時は、ごみ箱から元に戻せます。`r`n完全に消す時は、ごみ箱を空にしてください。")
  }
}
$Desk = [Environment]::GetFolderPath("Desktop")
$StartBat = Join-Path ([Environment]::GetFolderPath("Startup")) "見積アプリ常駐(自動起動).bat"
if (-not $env:MITSUMORI_UNINSTALL_TEST) { try { Main } catch { Say ("想定外のエラー: " + $_.Exception.Message); Write-Host "この画面の内容を担当に知らせてください"; Read-Host "Enter で閉じます" } }
