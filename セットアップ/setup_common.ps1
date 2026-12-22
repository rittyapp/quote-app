# 初期設定の共通部分(setup_gui.ps1・setup_install.ps1 が読み込む)。2026-12-19 作り直し
#  方針(ユーザー指示「一回でインストールできなくても進捗や方法を簡単に」「順序は合ってる?」「再起動は丁寧に」「ビルドした物の方が確実なら仕組みを見直す」):
#   - 必須の部品(Git・Python+部品・OpenCode)は winget を使わず、公式の『持ち運び版』を GitHub からダウンロードして
#     C:\自動見積もり作成\【6】DATA\runtime に置くだけ(管理者・PATH・Microsoft Store の偽 python・再起動に左右されない。ハッシュで確認)
#   - 手順は 1→10 の決まった順番。前の手順ができていないと次へ進まない。止まったら理由と手でやる方法を出し、もう一度押せば続きから
#   - 進み具合は runtime\setup_state.json に残す(窓を閉じても・再起動しても続きから)
$ErrorActionPreference = "Continue"
$script:SetupDir = $PSScriptRoot
$script:Here     = Split-Path $PSScriptRoot -Parent            # このスクリプトがあるプログラムのフォルダ(zip を展開した所のこともある)
$script:Rt       = Get-Content -LiteralPath (Join-Path $PSScriptRoot "runtime.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$script:RepoSlug = $script:Rt.repo
$script:DataDir  = $script:Here                                 # 互換(publish_github.ps1 が使う)

function Test-Network([string]$p) {
  if ($p.StartsWith("\\")) { return $true }
  try { return (New-Object System.IO.DriveInfo($p.Substring(0, 1))).DriveType -eq "Network" } catch { return $false }
}
# 入れる場所: 今の場所が「…\【6】DATA」で隣に【1】があれば そこ(今までの設置・sekkei2 の NAS)。それ以外は C:\自動見積もり作成
$leaf = Split-Path $script:Here -Leaf
$par  = Split-Path $script:Here -Parent
#  ただし NAS の場所は、開発している PC(runtime.json の dev_pcs = sekkei2)の時だけ。ほかの PC が NAS の 自動見積もりアプリサーバー初期設定.bat を開いた時は、その PC の C ドライブに入れる
$isDevPc = @($script:Rt.dev_pcs) -contains $env:COMPUTERNAME.ToUpper()
if ($leaf -like "【6】*" -and (Test-Path -LiteralPath (Join-Path $par "【1】見積もり前")) -and ($isDevPc -or -not (Test-Network $par))) { $script:BaseDir = $par }
elseif (Test-Path -LiteralPath "C:\自動見積もり作成\【6】DATA\.git") { $script:BaseDir = "C:\自動見積もり作成" }   # 前に入れた場所(そのまま使う)
else {
  # 新しく入れる時はデスクトップに(2026-12-19 ユーザー指示: 目立つ所に)。デスクトップが OneDrive の中の時は、同期で重く・壊れやすいので
  # ユーザーのフォルダに入れて、デスクトップにはフォルダへのショートカットを置く。フォルダはあとでどこへ動かしても動く
  $desk = [Environment]::GetFolderPath("Desktop")
  if ($desk -like "*OneDrive*") { $script:BaseDir = Join-Path $env:USERPROFILE "自動見積もり作成"; $script:DeskLink = $true }
  else { $script:BaseDir = Join-Path $desk "自動見積もり作成" }
}
$script:Prog     = Join-Path $script:BaseDir "【6】DATA"            # プログラム(GitHub の版)
$script:RtDir    = Join-Path $script:Prog "runtime"                 # 持ち運び版の Git・Python・OpenCode(2026-12-19: 【6】DATA の中に。GitHub には入れない)
$script:OldRtDir = Join-Path $script:BaseDir "runtime"              # 前の置き場所(見つけたら 【6】DATA\runtime へ移す)
$script:IsDev    = Test-Network $script:BaseDir                     # NAS の開発用(sekkei2)。GitHub から取り直さない
$script:Ports    = "8765-8769"
$script:FwName   = "見積アプリ(TCP 8765-8769)"
$script:StartupBat = Join-Path ([Environment]::GetFolderPath("Startup")) "見積アプリ常駐(自動起動).bat"
$script:LogDir   = Join-Path $env:LOCALAPPDATA "MitsumoriSetup"
New-Item -ItemType Directory -Force -Path $script:LogDir | Out-Null
$script:LogFile  = Join-Path $script:LogDir ("setup_" + (Get-Date -Format "yyyyMMdd") + ".log")
$script:StateFile = Join-Path $script:LogDir "setup_state.json"

function Write-Log([string]$t) {
  try { Add-Content -LiteralPath $script:LogFile -Value ((Get-Date -Format "HH:mm:ss") + " " + $t) -Encoding UTF8 } catch { }
}

# ───────── 進み具合(GUI とターミナルで共有) ─────────
function Get-State {
  try { if (Test-Path -LiteralPath $script:StateFile) { return (Get-Content -LiteralPath $script:StateFile -Raw -Encoding UTF8 | ConvertFrom-Json) } } catch { }
  return [pscustomobject]@{ running = ""; now = ""; restart = $false; steps = [pscustomobject]@{} }
}
function Set-Pct([int]$pct, [string]$label) {
  # 全体の進み具合(%)。ターミナルの上の進行バーと窓の題名、初期設定の画面のバーに出す
  $s = Get-State; $s | Add-Member -Force pct $pct; $s | Add-Member -Force pct_label $label
  try { [IO.File]::WriteAllText($script:StateFile, ($s | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding($false))) } catch { }
  try { Write-Progress -Activity "見積アプリの初期設定  全体 $pct%" -Status $label -PercentComplete ([Math]::Min(100, [Math]::Max(0, $pct))); $Host.UI.RawUI.WindowTitle = "初期設定 $pct% - $label" } catch { }
}
function Set-State([string]$key, [string]$state, [string]$detail, [string]$now = "") {
  $s = Get-State
  if (-not $s.steps) { $s | Add-Member -Force steps ([pscustomobject]@{}) }
  $s.steps | Add-Member -Force -NotePropertyName $key -NotePropertyValue ([pscustomobject]@{ state = $state; detail = $detail; at = (Get-Date -Format "MM/dd HH:mm") })
  $s | Add-Member -Force running $(if ($state -eq "run") { $key } else { "" })
  $s | Add-Member -Force now $now
  try { [IO.File]::WriteAllText($script:StateFile, ($s | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding($false))) } catch { }
}
function Set-Restart([bool]$v) {
  $s = Get-State; $s | Add-Member -Force restart $v
  try { [IO.File]::WriteAllText($script:StateFile, ($s | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding($false))) } catch { }
}

function Update-PathEnv {
  $m = [Environment]::GetEnvironmentVariable("Path", "Machine"); $u = [Environment]::GetEnvironmentVariable("Path", "User")
  $extra = @("$env:APPDATA\npm", "$env:LOCALAPPDATA\agy\bin", "$env:USERPROFILE\.local\bin", "$env:ProgramFiles\nodejs",
             (Join-Path $script:RtDir "git\cmd"), (Join-Path $script:RtDir "gh\bin"), (Join-Path $script:RtDir "opencode"))
  $env:Path = (@($m, $u) + $extra | Where-Object { $_ }) -join ";"
}

function Invoke-Cap {
  # 外部コマンドをターミナルを出さずに実行(タイムアウトつき)。日本語は UTF-8 で受ける
  param([string]$Exe, [string]$Arguments = "", [int]$TimeoutSec = 30, [string]$Dir = "")
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  if ($Exe -match '\.(cmd|bat)$') { $psi.FileName = "$env:SystemRoot\System32\cmd.exe"; $psi.Arguments = "/d /c `"`"$Exe`" $Arguments`"" }
  else { $psi.FileName = $Exe; $psi.Arguments = $Arguments }
  if ($Dir) { $psi.WorkingDirectory = $Dir }
  $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
  $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
  $psi.StandardOutputEncoding = [Text.Encoding]::UTF8; $psi.StandardErrorEncoding = [Text.Encoding]::UTF8
  $psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"; $psi.EnvironmentVariables["NO_COLOR"] = "1"
  try {
    $p = [System.Diagnostics.Process]::Start($psi)
    $oT = $p.StandardOutput.ReadToEndAsync(); $eT = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutSec * 1000)) { try { $p.Kill() } catch { }; return @{ Code = 124; Out = ""; Err = "応答がありません($TimeoutSec 秒)" } }
    return @{ Code = $p.ExitCode; Out = $oT.Result.Trim(); Err = $eT.Result.Trim() }
  } catch { return @{ Code = 127; Out = ""; Err = $_.Exception.Message } }
}
function Find-Cmd([string]$name) {
  # Microsoft Store の偽 python(WindowsApps)は使わない。winget は WindowsApps にあるのが正しいので除かない
  $c = Get-Command $name -ErrorAction SilentlyContinue | Where-Object { $_.CommandType -eq "Application" -and ($name -like "winget*" -or $_.Source -notlike "*\WindowsApps\*") } | Select-Object -First 1
  if ($c) { return $c.Source } else { return $null }
}
function Get-Ver([string]$exe, [string]$arg = "--version") {
  if (-not $exe) { return $null }
  $r = Invoke-Cap $exe $arg 30
  if ($r.Code -eq 0) { return ((($r.Out + " " + $r.Err).Trim() -split "`n")[0]).Trim() }
  return $null
}

# 持ち運び版の場所
function RtExe([string]$k) { $d = if ($script:Rt.$k.dest) { Join-Path $script:RtDir $script:Rt.$k.dest } else { $script:RtDir }; return (Join-Path $d $script:Rt.$k.exe) }
function Git-Exe { $g = RtExe "git"; if (Test-Path -LiteralPath $g) { return $g }; return (Find-Cmd "git") }
function Test-Py([string]$p) {
  # その Python が本当に起動するか(見積アプリと同じ起動のしかたで)。$true / $false
  if (-not $p -or -not (Test-Path -LiteralPath $p)) { return $false }
  $r = Invoke-Cap $p "-c `"import sys;print('%d.%d'%sys.version_info[:2]);sys.exit(0 if sys.version_info[:2]>=(3,9) else 1)`"" 30
  return ($r.Code -eq 0)
}
function Why-Py([string]$p) {
  # 起動できない理由の手がかり(止まった時に表に出す)
  $r = Invoke-Cap $p "-c `"print(1)`"" 30
  $ri = Invoke-Cap $p "-I -S -c `"print(1)`"" 30
  $code = "{0}(0x{1:X8})" -f $r.Code, ($r.Code -band 0xFFFFFFFF)
  $envs = @("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP") | Where-Object { [Environment]::GetEnvironmentVariable($_) } | ForEach-Object { "$_=" + [Environment]::GetEnvironmentVariable($_) }
  if ($ri.Code -eq 0) { return "起動の途中で落ちます(終了コード $code)。ユーザーの設定や追加の部品が原因です" + $(if ($envs) { "(環境変数 " + ($envs -join ", ") + ")" } else { "" }) }
  return "Python そのものが起動できません(終了コード $code)。ウイルス対策ソフト・Smart App Control が止めているか、ファイルが壊れています"
}
function Sys-Py {
  # この PC に普通に入っている Python(winget・公式インストーラー)。Microsoft Store の偽 python は使わない
  $cands = @()
  $py = Find-Cmd "py"
  if ($py) { foreach ($v in @("-3.12", "-3.11", "-3.10", "-3")) { $r = Invoke-Cap $py "$v -c `"import sys;print(sys.executable)`"" 15; if ($r.Code -eq 0 -and $r.Out) { $cands += ($r.Out -split "`n")[-1].Trim() } } }
  foreach ($c in @(Get-Command python -All -ErrorAction SilentlyContinue)) { if ($c.Source -notlike "*\WindowsApps\*") { $cands += $c.Source } }
  $cands += "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
  foreach ($c in ($cands | Select-Object -Unique)) { if (Test-Py $c) { return $c } }
  return $null
}
function Py-Exe {
  # 使う Python: 持ち運び版(【6】DATA\runtime)が動けばそれ。動かなければ、この PC に普通に入っている Python(2026-12-19)
  $p = RtExe "python"; if (Test-Py $p) { return $p }
  return (Sys-Py)
}
function OC-Exe { $o = RtExe "opencode"; if (Test-Path -LiteralPath $o) { return $o }; $c = Find-Cmd "opencode"; if (-not $c) { $c = Find-Cmd "opencode.cmd" }; return $c }

function Get-Local([string]$url, [int]$sec = 5) {
  # この PC の見積アプリに聞く。プロキシを通さず、localhost ではなく 127.0.0.1 で(localhost は IPv6 を先に試して遅れ、確認が時間切れになっていた。2026-12-19)
  try {
    $rq = [System.Net.HttpWebRequest]::Create($url)
    $rq.Proxy = $null; $rq.Timeout = $sec * 1000; $rq.ReadWriteTimeout = $sec * 1000; $rq.KeepAlive = $false
    $rs = $rq.GetResponse()
    try { $sr = New-Object System.IO.StreamReader($rs.GetResponseStream(), [Text.Encoding]::UTF8); return $sr.ReadToEnd() } finally { $rs.Close() }
  } catch { return $null }
}
function Get-AppUrls {
  $port = 0
  foreach ($p in 8765..8769) {
    $c = Get-Local "http://127.0.0.1:$p/api/ping" 5
    if ($c -and $c -match "auto-quote") { $port = $p; try { $main = ($c | ConvertFrom-Json).url } catch { $main = $null }; break }
  }
  if ($port -eq 0) { return $null }
  $urls = @()
  $ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } | Select-Object -ExpandProperty IPAddress)
  foreach ($ip in $ips) { $urls += "http://${ip}:$port" }
  $urls += "http://$($env:COMPUTERNAME.ToLower()):$port"
  # Main = 見積アプリが決めたアドレス(サーバーPCもほかの PC も同じ。2026-12-19)。ショートカットはこれで作る
  if (-not $main -or $main -like "*localhost*") { $main = $urls[0] }
  return @{ Port = $port; Urls = @($main); Main = $main; Local = "http://127.0.0.1:$port" }
}

# ───────── 手順 ─────────
# Req = 必須(1→10 の順で進める)。Opt = 任意(選んだ時だけ)。How = 止まった時に手でやる方法
function Get-Steps {
  @(
    @{ Key = "check";    No = "1"; Req = $true; Name = "事前チェック";                 What = "Windows 11・空き容量・インターネット(配布元・PyPI)";
       How = "Windows 11 にする / C ドライブを 3GB 以上あける / 社内のプロキシ・フィルタで github.com と pypi.org が開けるか確かめる" },
    @{ Key = "git";      No = "2"; Req = $true; Name = "Git(持ち運び版)";              What = "配布元からプログラムを取る・更新する。$($script:Rt.git.mb)MB";
       How = "ブラウザで次を開いて保存し、$($script:RtDir)\git に展開: $($script:Rt.git.url)" },
    @{ Key = "program";  No = "3"; Req = $true; Name = "プログラム(配布元の版)";        What = "$($script:Prog) に入れる(データは消えない)";
       How = "配布元の $($script:RepoSlug) が見られるか確かめる(非公開なら 任意の『配布元ログイン』を先に)" },
    @{ Key = "python";   No = "4"; Req = $true; Name = "Python 3.12(持ち運び版)と部品";   What = "見積アプリ本体。PDF・Excel・OCR・トレイの部品も入れる。合計 約300MB";
       How = "ネットワークを確かめて、もう一度『もう一度 / 続きから』。部品だけ失敗した時は、ターミナルに出た部品の名前を担当に知らせる" },
    @{ Key = "opencode"; No = "5"; Req = $true; Name = "OpenCode(持ち運び版)と動作テスト"; What = "普段の解析AI。無料モデルで返事が来るところまで確かめる。$($script:Rt.opencode.mb)MB";
       How = "動作テストだけ失敗した時は、見積アプリの常駐モニターで別の無料モデルを選べます" },
    @{ Key = "folders";  No = "6"; Req = $true; Name = "データのフォルダ";              What = "【1】〜【5】を $($script:BaseDir) に作る(データはこの PC に保存)"; How = "" },
    @{ Key = "firewall"; No = "7"; Req = $true; Name = "ファイアウォール(管理者の確認)";   What = "ほかの PC からブラウザで開けるように TCP $($script:Ports) を許可(LAN のサーバー探し UDP 8765 も)";
       How = "『はい』を押せなかった時は、会社の管理者に TCP $($script:Ports) の受信許可を頼む(この PC だけで使うなら無くても動く)" },
    @{ Key = "autostart";No = "8"; Req = $true; Name = "自動起動";                     What = "Windows にサインインしたらタスクトレイで起動"; How = "" },
    @{ Key = "app";      No = "9"; Req = $true; Name = "見積アプリの起動とアクセス URL";  What = "起動して、ほかの PC から開くアドレスを出す。デスクトップにショートカット";
       How = "タスクトレイのアイコン → ログ を見る。直らなければ、ログの最後の数行を担当に知らせる" },
    @{ Key = "techs";    No = "10"; Req = $true; Name = "テックス自動入力(exe を作る)";   What = "テックスの見積入力へ自動で入れる TechsInput.exe を 【6】DATA\テックス自動入力 に作る(2〜5分)。ほかの PC はここから受け取る";
       How = "ネットワークを確かめて、もう一度『もう一度 / 続きから』。テックスを使わないなら、このままでも見積アプリは動きます" },
    @{ Key = "hakudo";   No = "+"; Req = $false; Name = "白銅のアカウント";            What = "アプリの画面で入れて、ログインできたら資格情報マネージャーに保存"; How = "" },
    @{ Key = "claude";   No = "+"; Req = $false; Name = "Claude Code(有料・任意)";     What = "使う時だけ。Pro / Max のアカウントでログイン"; How = "https://docs.claude.com/ja/docs/claude-code/setup" },
    @{ Key = "agy";      No = "+"; Req = $false; Name = "Antigravity CLI agy(有料・任意)"; What = "使う時だけ。Google アカウント か APIキー"; How = "https://antigravity.google/" },
    @{ Key = "gemini";   No = "+"; Req = $false; Name = "Gemini CLI(任意)";          What = "予備。Node.js も入れる(winget)"; How = "https://github.com/google-gemini/gemini-cli" },
    @{ Key = "gh";       No = "+"; Req = $false; Name = "配布元ログイン(任意)";       What = "リポジトリを非公開にした時・配布元へ送る PC だけ"; How = "" },
    @{ Key = "reset";    No = "+"; Req = $false; Name = "プログラムを 配布元の版に戻す"; What = "更新が『書き換えられている』で止まった時だけ。データはそのまま"; How = "" }
  )
}

function Test-Step([string]$key) {
  switch ($key) {
    "check" {
      $p = @()
      $b = [Environment]::OSVersion.Version.Build
      if ($b -lt 22000) { $p += "Windows 11 ではありません(ビルド $b)" }
      $drive = (Split-Path $script:BaseDir -Qualifier)
      try { $free = (Get-PSDrive $drive.TrimEnd(":")).Free / 1GB; if ($free -lt 3) { $p += ("{0} の空きが {1:N1}GB しかありません(3GB 以上必要)" -f $drive, $free) } } catch { }
      foreach ($h in @("https://github.com", "https://pypi.org/simple/pip/")) {
        try { [void](Invoke-WebRequest -Uri $h -UseBasicParsing -Method Head -TimeoutSec 15) } catch { $p += "$h につながりません" }
      }
      if ($p.Count) { return @{ State = "ng"; Detail = ($p -join " / ") } }
      $sac = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy" -Name VerifiedAndReputablePolicyState -ErrorAction SilentlyContinue).VerifiedAndReputablePolicyState
      if ($sac -eq 1) { return @{ State = "warn"; Detail = "Windows 11(ビルド $b)・ネットOK。※ Smart App Control がオンです。署名の無い部品が止められたら、手順4で理由と直し方を出します" } }
      return @{ State = "ok"; Detail = "Windows 11(ビルド $b)・空きOK・配布元と PyPI につながります" + $(if ($sac -eq 2) { "(Smart App Control は評価モード)" } else { "" }) }
    }
    "git" {
      $g = Git-Exe
      if ($g) { return @{ State = "ok"; Detail = (Get-Ver $g) + "  $g" } }
      return @{ State = "ng"; Detail = "まだ入っていません" }
    }
    "program" {
      if ($script:IsDev) { return @{ State = "ok"; Detail = "NAS の開発用フォルダ($script:Prog)。ここから更新はしません" } }
      if (-not (Test-Path -LiteralPath (Join-Path $script:Prog ".git"))) { return @{ State = "ng"; Detail = "まだ入っていません($script:Prog)" } }
      $g = Git-Exe
      if (-not $g) { return @{ State = "warn"; Detail = "入っています(Git が無いので版を確かめられません)" } }
      $h = Invoke-Cap $g "-C `"$script:Prog`" log -1 --format=%h_%cd --date=format:%m/%d_%H:%M" 15
      $f = Invoke-Cap $g "-C `"$script:Prog`" fetch -q origin" 60
      $b = Invoke-Cap $g "-C `"$script:Prog`" rev-list --count HEAD..origin/main" 15
      if ($b.Code -eq 0 -and [int]$b.Out -gt 0) { return @{ State = "ng"; Detail = "配布元に新しい版があります($($b.Out)件)。取り込みます  今の版 $($h.Out)" } }
      return @{ State = "ok"; Detail = "配布元の最新の版 $($h.Out)  $script:Prog" }
    }
    "python" {
      $p = Py-Exe
      if (-not $p) {
        $rp = RtExe "python"
        if (Test-Path -LiteralPath $rp) { return @{ State = "ng"; Detail = "持ち運び版の Python が動きません: " + (Why-Py $rp) + "。『もう一度 / 続きから』で入れ直します(だめなら公式のインストーラーで入れます)" } }
        return @{ State = "ng"; Detail = "まだ入っていません" }
      }
      $r = Invoke-Cap $p "`"$(Join-Path $script:Prog 'tools\check_env.py')`" --json" 120
      $j = $null; try { $j = $r.Out | ConvertFrom-Json } catch { }
      if (-not $j -or -not $j.python) {
        $why = (($r.Err + " " + $r.Out).Trim() -replace "\s+", " "); if ($why.Length -gt 200) { $why = $why.Substring(0, 200) + "…" }
        return @{ State = "ng"; Detail = "Python($p)が動きませんでした(終了コード $($r.Code)): $why" }
      }
      $crashM = @($j.rows | Where-Object { $_.crash -and $_.must } | ForEach-Object { $_.pip })
      $crashO = @($j.rows | Where-Object { $_.crash -and -not $_.must } | ForEach-Object { $_.pip })
      if ($crashM.Count) { return @{ State = "ng"; Detail = "Python $($j.python) / 読み込むと落ちる部品(必須): " + ($crashM -join ", ") + "。『もう一度 / 続きから』で直し方を試します" } }
      $blocked = @($j.rows | Where-Object { -not $_.ok -and $_.err -match "ポリシー|policy|ブロック|blocked|4551" })
      if ($blocked.Count) { return @{ State = "ng"; Detail = "Smart App Control が部品(" + (($blocked | ForEach-Object { $_.pip }) -join ", ") + ")を止めています。設定 → プライバシーとセキュリティ → Windows セキュリティ → アプリとブラウザーの制御 → Smart App Control を『オフ』にすると動きます(一度オフにすると Windows を入れ直すまでオンに戻せません。会社のPCなら管理者に相談)" } }
      if ($j.missing_must.Count) { return @{ State = "ng"; Detail = "Python $($j.python) / 足りない部品: " + ($j.missing_must -join ", ") } }
      if ($crashO.Count) { return @{ State = "warn"; Detail = "Python $($j.python) / 必須OK。読み込むと落ちる部品(任意・OCR): " + ($crashO -join ", ") + "。『もう一度 / 続きから』で直すか外します" } }
      if ($j.missing_opt.Count) { return @{ State = "warn"; Detail = "Python $($j.python) / 必須OK・無い(任意): " + ($j.missing_opt -join ", ") } }
      return @{ State = "ok"; Detail = "Python $($j.python) / 部品 $($j.rows.Count) 個そろっています" }
    }
    "opencode" {
      $o = OC-Exe
      if (-not $o) { return @{ State = "ng"; Detail = "まだ入っていません" } }
      $s = Get-State
      $t = $s.steps.opencode_test
      $v = Get-Ver $o
      if ($t -and $t.state -eq "ok") { return @{ State = "ok"; Detail = "$v / 動作テストOK($($t.detail))" } }
      if ($t) { return @{ State = "warn"; Detail = "$v / 動作テスト: $($t.detail)" } }
      return @{ State = "warn"; Detail = "$v / 動作テストはまだ" }
    }
    "folders" {
      $miss = @(@("【1】見積もり前", "【2】見積もり中", "【3】見積もり済み", "【5】仕入れ見積もり") | Where-Object { -not (Test-Path -LiteralPath (Join-Path $script:BaseDir $_)) })
      if (-not (@("【4】材料見積もり", "【4】提出用見積もり", "【4】見積もり") | Where-Object { Test-Path -LiteralPath (Join-Path $script:BaseDir $_) })) { $miss += "【4】" }
      if ($miss.Count) { return @{ State = "ng"; Detail = "ありません: " + ($miss -join " ") } }
      return @{ State = "ok"; Detail = $script:BaseDir }
    }
    "firewall" {
      $r = Get-NetFirewallRule -DisplayName $script:FwName -ErrorAction SilentlyContinue
      if ($r -and $r.Enabled -eq "True") { return @{ State = "ok"; Detail = "許可済み(プライベート・ドメインのネットワーク)" } }
      return @{ State = "ng"; Detail = "まだ許可していません" }
    }
    "autostart" {
      if (Test-Path -LiteralPath $script:StartupBat) {
        $body = [IO.File]::ReadAllText($script:StartupBat, [Text.Encoding]::GetEncoding(932))
        if ($body -like "*$script:Prog*") { return @{ State = "ok"; Detail = "オン" } }
        return @{ State = "ng"; Detail = "前の場所の見積アプリを起動する設定になっています(作り直します)" }
      }
      $s = Get-State
      if ($s.steps.autostart -and $s.steps.autostart.state -eq "skip") { return @{ State = "skip"; Detail = "使わない(選ばなかった)" } }
      return @{ State = "ng"; Detail = "オフ" }
    }
    "techs" {
      $d = Join-Path $script:Prog "テックス自動入力\DATA"
      if (-not (Test-Path -LiteralPath (Join-Path $d "app\main.py"))) { return @{ State = "ng"; Detail = "プログラムがありません(手順3)" } }
      $exe = Join-Path $d "bin\TechsInput\TechsInput.exe"
      if (-not (Test-Path -LiteralPath $exe)) { return @{ State = "ng"; Detail = "TechsInput.exe がまだありません" } }
      $t = (Get-Item -LiteralPath $exe).LastWriteTime
      if (Get-ChildItem -LiteralPath (Join-Path $d "app") -Filter *.py | Where-Object { $_.LastWriteTime -gt $t.AddMinutes(1) }) { return @{ State = "warn"; Detail = "プログラムが新しくなっています(exe を作り直します)" } }
      return @{ State = "ok"; Detail = $exe }
    }
    "app" {
      $a = Get-AppUrls
      $need = @("見積本体起動.bat", "自動見積もり（クライアント接続）.url") | Where-Object { -not (Test-Path -LiteralPath (Join-Path $script:BaseDir $_)) }
      if ($a -and $need) { return @{ State = "ng"; Detail = "動いています。フォルダの横のショートカット(" + ($need -join "・") + ")がまだです" } }
      if ($a) { return @{ State = "ok"; Detail = "動いています: " + ($a.Urls -join "  ") } }
      return @{ State = "ng"; Detail = "動いていません" }
    }
    "hakudo" {
      $a = Get-AppUrls
      if (-not $a) { return @{ State = "info"; Detail = "見積アプリを起動してから" } }
      $s = $null; try { $s = (Get-Local ($a.Local + "/api/hakudo/status") 10) | ConvertFrom-Json } catch { }
      if (-not $s) { return @{ State = "warn"; Detail = "確かめられませんでした" } }
      if ($s.found) { return @{ State = "ok"; Detail = "登録済み $($s.user)" } }
      return @{ State = "info"; Detail = "未登録(白銅はお試し見積になります)" }
    }
    "claude" {
      $c = Find-Cmd "claude"
      if (-not $c) { return @{ State = "info"; Detail = "入っていません" } }
      if ((Test-Path "$env:USERPROFILE\.claude\.credentials.json") -or [Environment]::GetEnvironmentVariable("ANTHROPIC_API_KEY", "User")) { return @{ State = "ok"; Detail = (Get-Ver $c) + " / ログイン済み" } }
      return @{ State = "warn"; Detail = (Get-Ver $c) + " / ログインしていません" }
    }
    "agy" {
      $c = Find-Cmd "agy"
      if (-not $c) { return @{ State = "info"; Detail = "入っていません" } }
      return @{ State = "ok"; Detail = (Get-Ver $c) + "(ログインは agy を開いて確かめます)" }
    }
    "gemini" {
      $c = Find-Cmd "gemini"; if (-not $c) { $c = Find-Cmd "gemini.cmd" }
      if (-not $c) { return @{ State = "info"; Detail = "入っていません" } }
      if (Test-Path "$env:USERPROFILE\.gemini\oauth_creds.json") { return @{ State = "ok"; Detail = (Get-Ver $c) + " / ログイン済み" } }
      return @{ State = "warn"; Detail = (Get-Ver $c) + " / ログインしていません" }
    }
    "reset" { return @{ State = "info"; Detail = "必要な時だけ" } }
    "gh" {
      $g = RtExe "gh"; if (-not (Test-Path -LiteralPath $g)) { $g = Find-Cmd "gh" }
      if (-not $g) { return @{ State = "info"; Detail = "入っていません(公開リポジトリなら不要)" } }
      $r = Invoke-Cap $g "auth status --hostname github.com" 20
      if ($r.Code -eq 0) { return @{ State = "ok"; Detail = "ログイン済み" } }
      return @{ State = "warn"; Detail = "ログインしていません" }
    }
  }
  return @{ State = "info"; Detail = "" }
}
