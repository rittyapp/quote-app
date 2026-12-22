# 見積アプリに「ほかの PC で動いているサーバー」からつなぐ(見積アプリ起動.bat が失敗した時に呼ばれる)
# 【6】DATA\server.json を読み、/api/ping が返るアプリをブラウザで開く。Python は使わない(Windows 標準の PowerShell だけ)
param([string]$Info = (Join-Path (Split-Path $PSScriptRoot -Parent) "server.json"))
$ErrorActionPreference = "SilentlyContinue"
if (-not (Test-Path -LiteralPath $Info)) {
  Write-Host "[!] server.json がありません(まだどの PC でも見積アプリが起動されていません)"
  exit 1
}
$d = Get-Content -LiteralPath $Info -Raw -Encoding UTF8 | ConvertFrom-Json
$list = @()
foreach ($p in $d.servers.PSObject.Properties) {
  $s = $p.Value
  if ($s.status -eq "running") { $list += $s }
}
$list = $list | Sort-Object { [datetime]$_.heartbeat_at } -Descending
foreach ($s in $list) {
  foreach ($u in $s.urls) {
    if ($u -like "*localhost*" -and $s.host -ne $env:COMPUTERNAME) { continue }   # localhost はその PC 自身だけ
    try {
      $r = Invoke-WebRequest -Uri ($u + "/api/ping") -UseBasicParsing -TimeoutSec 3
      $j = $r.Content | ConvertFrom-Json
      if ($j.app -eq "auto-quote") {
        Write-Host ("[OK] " + $s.host + " で動いている見積アプリにつなぎます: " + $u)
        Start-Process $u
        exit 0
      }
    } catch { }
    Write-Host ("     つながりません: " + $u)
  }
}
Write-Host "[!] 動いている見積アプリが見つかりませんでした(どこかの PC で「見積アプリ起動」を開いてください)"
exit 1
