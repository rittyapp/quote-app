# 見積アプリの初期設定(画面)。Windows 11 専用。自動見積もりアプリサーバー初期設定.bat から開く。2026-12-19 作り直し
#  ・必須は 1→10 の決まった順番。『もう一度 / 続きから』1つで、できていない所から順に進む(止まったら理由と直し方)
#  ・任意(白銅・Claude Code・agy・Gemini・GitHub ログイン)は選んだ物だけ
#  ・進み具合はターミナルと共有して、この画面に1秒ごとに出す。再起動が要る時は『再起動して続きから』
param([switch]$Fresh)      # -Fresh = GitHub から取ってきたばかり(もう一度は確かめない。取り直しの繰り返しを防ぐ)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
. (Join-Path $PSScriptRoot "setup_common.ps1")
[System.Windows.Forms.Application]::EnableVisualStyles()
Update-PathEnv

# --- インストールの一番最初: LAN にもう見積サーバーが動いていないか探す(2026-12-21 ユーザー指示) ---
#   見つかったら インストールは全部やめて、クライアント接続(デスクトップにショートカット)だけにして画面を閉じる。
#   サーバーが無い時だけ、このあとの許諾書 → インストールへ進む。探すのは UDP(すぐ)→ 答えが無ければ TCP 8765(数秒)。
function Test-SameBase($o) {
  # 見つかったサーバーが、この初期設定で入れる場所と同じフォルダ(NAS 上の同じ見積アプリ)なら別のサーバーとは数えない
  try { return ("$($o.base)".TrimEnd('\') -ne "" -and "$($o.base)".TrimEnd('\') -ieq "$script:BaseDir".TrimEnd('\')) } catch { return $false }
}
function Find-LanServerTcp($mine) {
  # UDP の問い合わせがサーバー側のファイアウォールで止まる時のため、同じネットワーク(/24)の TCP 8765 を直接たずねる(2026-12-21)
  #   TCP 8765 はブラウザで使うので、サーバーでは必ず開いている。つながった相手だけ /api/ping で見積アプリか確かめる
  $found = @{}; $conns = New-Object System.Collections.Generic.List[object]
  $nets = @($mine | ForEach-Object { ($_.Split(".")[0..2]) -join "." } | Select-Object -Unique | Select-Object -First 4)
  foreach ($n in $nets) {
    for ($i = 1; $i -le 254; $i++) {
      $t = "$n.$i"; if ($mine -contains $t) { continue }
      try { $c = New-Object System.Net.Sockets.TcpClient; $conns.Add(@($t, $c, $c.ConnectAsync($t, 8765))) } catch {}
    }
  }
  $end = (Get-Date).AddMilliseconds(1500)
  while ((Get-Date) -lt $end -and @($conns | Where-Object { -not $_[2].IsCompleted }).Count -gt 0) { Start-Sleep -Milliseconds 100 }
  $hit = @()
  foreach ($x in $conns) {
    $ok = $false; try { $ok = ($x[2].IsCompleted -and -not $x[2].IsFaulted -and $x[1].Connected) } catch {}
    try { $x[1].Close() } catch {}
    if ($ok) { $hit += $x[0] }
  }
  foreach ($t in $hit) {
    try {
      $rq = [System.Net.HttpWebRequest]::Create("http://${t}:8765/api/ping"); $rq.Timeout = 3000; $rq.Proxy = $null
      $rs = $rq.GetResponse(); $sr = New-Object System.IO.StreamReader($rs.GetResponseStream(), [System.Text.Encoding]::UTF8); $o = $sr.ReadToEnd() | ConvertFrom-Json; $rs.Close()
      if ($o.app -eq "auto-quote" -and "$($o.host)" -ne $env:COMPUTERNAME -and -not (Test-SameBase $o)) {
        if (-not $o.url -or "$($o.url)" -match "localhost|127\.0\.0\.1") { $o | Add-Member -NotePropertyName url -NotePropertyValue "http://${t}:8765/" -Force }
        $found["$($o.host)"] = $o
      }
    } catch {}
  }
  return $found
}
function Find-LanServer {
  $mine = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } | Select-Object -ExpandProperty IPAddress)
  $targets = New-Object System.Collections.Generic.List[string]; $targets.Add("255.255.255.255")
  foreach ($ip in $mine) { $p = $ip.Split("."); if ($p.Count -eq 4) { $b = ($p[0..2] -join ".") + ".255"; if (-not $targets.Contains($b)) { $targets.Add($b) } } }
  $found = @{}
  try {
    $u = New-Object System.Net.Sockets.UdpClient; $u.EnableBroadcast = $true; $u.Client.ReceiveTimeout = 300
    $ask = [System.Text.Encoding]::ASCII.GetBytes("auto-quote?")
    foreach ($t in $targets) { try { [void]$u.Send($ask, $ask.Length, $t, 8765) } catch {} }
    $end = (Get-Date).AddSeconds(1.8)
    while ((Get-Date) -lt $end) {
      try {
        $ep = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)
        $d = $u.Receive([ref]$ep)
        $o = [System.Text.Encoding]::UTF8.GetString($d) | ConvertFrom-Json
        if ($o.app -eq "auto-quote" -and $o.url -and ($mine -notcontains $ep.Address.ToString()) -and ("$($o.host)" -ne $env:COMPUTERNAME) -and -not (Test-SameBase $o)) { $found["$($o.host)"] = $o }
      } catch {}
    }
    $u.Close()
  } catch {}
  if ($found.Count -eq 0) {                  # UDP で答えが無い時だけ TCP でたずねる(数秒かかる)
    $t = Find-LanServerTcp $mine
    foreach ($k in $t.Keys) { $found[$k] = $t[$k] }
  }
  return @($found.Values)
}
function Offer-ClientConnect($servers) {
  $lines = ($servers | ForEach-Object { "  ・$($_.host)  ($($_.url))" }) -join "`r`n"
  $msg = "この会社のネットワークに、自動見積もりアプリのサーバーがすでに動いています。`r`n`r`n$lines`r`n`r`nインストールは行いません(サーバーは1台だけで、ほかの PC はブラウザで接続します)。`r`n(この PC に途中まで入れた物があっても使いません。不要なら「自動見積もり作成」フォルダを消してかまいません)`r`n接続先のショートカットをデスクトップに作りますか?`r`n`r`n[OK] 作って終了    [キャンセル] 何も作らずに終了"
  $r = [System.Windows.Forms.MessageBox]::Show($msg, "自動見積もりアプリ: サーバーが見つかりました", "OKCancel", "Question")
  if ($r -eq "OK") {
    $desk = [Environment]::GetFolderPath("Desktop"); $made = @()
    foreach ($sv in $servers) {
      $name = "自動見積もりアプリ($($sv.host)).url"; $f = Join-Path $desk $name
      [System.IO.File]::WriteAllText($f, "[InternetShortcut]`r`nURL=$($sv.url)`r`n", [System.Text.Encoding]::ASCII)
      $made += $name
    }
    [void][System.Windows.Forms.MessageBox]::Show("デスクトップに作りました。`r`n`r`n" + ($made -join "`r`n") + "`r`n`r`nダブルクリックすると、ブラウザで見積アプリが開きます。", "自動見積もりアプリ", "OK", "Information")
  }
}
# 2026-12-21 ユーザー指示「LAN 内に自動見積もりがあるのにインストールが進む」: 前は『この PC に app.py があれば探さない』だったため、
#   途中まで入れた PC(手順1〜5 だけ済んだ等)で探さずに進んでいた。いつでも探す(自分自身と、同じフォルダの見積アプリは数えない)
$sv = @(Find-LanServer)
if ($sv.Count -gt 0) { Offer-ClientConnect $sv; exit 0 }

# --- 利用許諾書(テスト利用)に同意してもらう。同意は PC ごとに1回(許諾書の版が変わったらもう一度) ---
function Confirm-License {
  $txtPath = Join-Path $script:Here "利用許諾書.txt"
  if (-not (Test-Path -LiteralPath $txtPath)) { $txtPath = Join-Path $PSScriptRoot "..\docs\利用許諾書.txt" }
  if (-not (Test-Path -LiteralPath $txtPath)) { return $true }          # 許諾書が無い版(開発用)は聞かない
  $text = [System.IO.File]::ReadAllText($txtPath, [System.Text.Encoding]::UTF8)
  $ver = ([regex]::Match($text, "版 (\S+)")).Groups[1].Value
  $dir = Join-Path $env:LOCALAPPDATA "MitsumoriSetup"; New-Item -ItemType Directory -Force -Path $dir | Out-Null
  $ok = Join-Path $dir "license_agreed.txt"
  if ((Test-Path -LiteralPath $ok) -and ((Get-Content -LiteralPath $ok -Raw).Trim() -like "$ver*")) { return $true }
  $f = New-Object System.Windows.Forms.Form
  $f.Text = "自動見積もりアプリ 利用許諾書"; $f.Size = New-Object System.Drawing.Size(860, 720); $f.StartPosition = "CenterScreen"
  $f.Font = New-Object System.Drawing.Font("Yu Gothic UI", 10)
  $lab = New-Object System.Windows.Forms.Label; $lab.Dock = "Top"; $lab.Height = 44; $lab.Padding = New-Object System.Windows.Forms.Padding(8, 10, 8, 0)
  $lab.Text = "最後まで読んで、同意する場合は『同意して進む』を押してください。同意しない場合は、インストールは行いません。"
  $tb = New-Object System.Windows.Forms.TextBox; $tb.Multiline = $true; $tb.ReadOnly = $true; $tb.ScrollBars = "Vertical"; $tb.Dock = "Fill"
  $tb.Font = New-Object System.Drawing.Font("Yu Gothic UI", 10); $tb.Text = $text; $tb.BackColor = [System.Drawing.Color]::White
  $pn = New-Object System.Windows.Forms.FlowLayoutPanel; $pn.Dock = "Bottom"; $pn.Height = 56; $pn.FlowDirection = "RightToLeft"; $pn.Padding = New-Object System.Windows.Forms.Padding(8)
  $bY = New-Object System.Windows.Forms.Button; $bY.Text = "同意して進む"; $bY.AutoSize = $true; $bY.MinimumSize = New-Object System.Drawing.Size(140, 36); $bY.DialogResult = "OK"
  $bN = New-Object System.Windows.Forms.Button; $bN.Text = "同意しない(終了)"; $bN.AutoSize = $true; $bN.MinimumSize = New-Object System.Drawing.Size(140, 36); $bN.DialogResult = "Cancel"
  $pn.Controls.Add($bY); $pn.Controls.Add($bN)
  $f.Controls.Add($tb); $f.Controls.Add($pn); $f.Controls.Add($lab); $f.AcceptButton = $bY; $f.CancelButton = $bN
  if ($f.ShowDialog() -ne "OK") { return $false }
  [System.IO.File]::WriteAllText($ok, "$ver  同意日時 $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  PC $env:COMPUTERNAME", (New-Object System.Text.UTF8Encoding($false)))
  return $true
}
if (-not (Confirm-License)) { exit 0 }

$font  = New-Object System.Drawing.Font("Yu Gothic UI", 10)
$fontB = New-Object System.Drawing.Font("Yu Gothic UI", 10, [System.Drawing.FontStyle]::Bold)
$fontL = New-Object System.Drawing.Font("Yu Gothic UI", 12, [System.Drawing.FontStyle]::Bold)
$COL = @{ ok = [System.Drawing.Color]::FromArgb(22, 128, 61); ng = [System.Drawing.Color]::FromArgb(185, 28, 28); warn = [System.Drawing.Color]::FromArgb(180, 83, 9)
        info = [System.Drawing.Color]::FromArgb(100, 100, 100); run = [System.Drawing.Color]::FromArgb(29, 78, 216); skip = [System.Drawing.Color]::FromArgb(100, 100, 100) }
$MARK = @{ ok = "✔ 済み"; ng = "✖ まだ"; warn = "△ 注意"; info = "－"; run = "▶ 実行中"; skip = "－ 使わない"; wait = "…" }

$form = New-Object System.Windows.Forms.Form
$form.Text = "自動見積もりアプリ サーバー初期設定(Windows 11)  版 $($script:Rt.setup_version)"
$form.Size = New-Object System.Drawing.Size(1180, 820); $form.MinimumSize = New-Object System.Drawing.Size(900, 600)
$form.StartPosition = "CenterScreen"; $form.Font = $font

# 画面の割り付け: 上(説明)・真ん中(表)・下(メッセージとボタン)を3段の表で並べる(2026-12-19 表が説明の下に潜っていたのを直した)
$layout = New-Object System.Windows.Forms.TableLayoutPanel
$layout.Dock = "Fill"; $layout.ColumnCount = 1; $layout.RowCount = 3
[void]$layout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
[void]$layout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::Percent, 100)))
[void]$layout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
[void]$layout.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::Percent, 100)))
$form.Controls.Add($layout)

$topPanel = New-Object System.Windows.Forms.FlowLayoutPanel
$topPanel.Dock = "Fill"; $topPanel.AutoSize = $true; $topPanel.FlowDirection = "TopDown"; $topPanel.WrapContents = $false
$topPanel.Padding = New-Object System.Windows.Forms.Padding(8, 6, 8, 4)
$top = New-Object System.Windows.Forms.Label
$top.AutoSize = $true; $top.MaximumSize = New-Object System.Drawing.Size(1120, 0)
$where = if ($script:IsDev) { "(NAS の開発用。配布元から取り直しません)" } else { "" }
$top.Text = "PC: $env:COMPUTERNAME    入れる場所: $script:BaseDir $where(フォルダごと別の場所や NAS へ動かしても動きます)`r`n開くと必須の手順を上から順に自動で進めます。途中で止まったら、直してから『もう一度 / 続きから』を押せば続きからです。白銅・有料AI は『選ぶ』に印を付けて『もう一度 / 続きから』。"
$topPanel.Controls.Add($top)
$layout.Controls.Add($topPanel, 0, 0)

$grid = New-Object System.Windows.Forms.DataGridView
$grid.Dock = "Fill"; $grid.ColumnHeadersHeightSizeMode = "AutoSize"; $grid.AllowUserToAddRows = $false; $grid.AllowUserToDeleteRows = $false; $grid.RowHeadersVisible = $false
$grid.SelectionMode = "FullRowSelect"; $grid.MultiSelect = $false; $grid.AutoSizeRowsMode = "AllCells"
$grid.BackgroundColor = [System.Drawing.Color]::White; $grid.BorderStyle = "None"; $grid.DefaultCellStyle.WrapMode = "True"
$colSel = New-Object System.Windows.Forms.DataGridViewCheckBoxColumn; $colSel.HeaderText = "選ぶ"; $colSel.Width = 50; [void]$grid.Columns.Add($colSel)
foreach ($h in @(@("順", 36), @("手順", 250), @("状態", 90), @("今の状態", 480), @("内容", 260))) {
  $c = New-Object System.Windows.Forms.DataGridViewTextBoxColumn; $c.HeaderText = $h[0]; $c.Width = $h[1]; $c.ReadOnly = $true; [void]$grid.Columns.Add($c)
}
$grid.Columns[4].AutoSizeMode = "Fill"
$layout.Controls.Add($grid, 0, 1)

$bottom = New-Object System.Windows.Forms.FlowLayoutPanel
$bottom.Dock = "Fill"; $bottom.AutoSize = $true; $bottom.FlowDirection = "TopDown"; $bottom.WrapContents = $false
$bottom.Padding = New-Object System.Windows.Forms.Padding(8, 4, 8, 8)
$layout.Controls.Add($bottom, 0, 2)
$msg = New-Object System.Windows.Forms.Label
$msg.AutoSize = $true; $msg.MaximumSize = New-Object System.Drawing.Size(1120, 0); $msg.MinimumSize = New-Object System.Drawing.Size(1120, 40); $msg.Font = $fontB
$bottom.Controls.Add($msg)
$pbar = New-Object System.Windows.Forms.ProgressBar
$pbar.Size = New-Object System.Drawing.Size(1120, 22); $pbar.Maximum = 100
$bottom.Controls.Add($pbar)
$urlBox = New-Object System.Windows.Forms.TextBox
$urlBox.ReadOnly = $true; $urlBox.Font = $fontL; $urlBox.Size = New-Object System.Drawing.Size(1120, 30)
$bottom.Controls.Add($urlBox)
$btns = New-Object System.Windows.Forms.FlowLayoutPanel
$btns.AutoSize = $true; $btns.WrapContents = $true; $btns.MaximumSize = New-Object System.Drawing.Size(1130, 0)
$bottom.Controls.Add($btns)
function New-Btn([string]$t, [int]$x, [int]$wt, [bool]$primary = $false) {
  $b = New-Object System.Windows.Forms.Button
  $b.Text = $t; $b.AutoSize = $true; $b.MinimumSize = New-Object System.Drawing.Size($wt, 42); $b.Margin = New-Object System.Windows.Forms.Padding(0, 6, 8, 0)
  if ($primary) { $b.Font = $fontL; $b.BackColor = $COL.run; $b.ForeColor = [System.Drawing.Color]::White; $b.FlatStyle = "Flat" }
  $btns.Controls.Add($b); return $b
}
$bGo     = New-Btn "もう一度 / 続きから" 0 220 $true      # 開いた時は自動で始まる。止まった後に直してから押す用
$bLog    = New-Btn "ログを開く(メモ帳)" 0 160      # 100% でない時だけ出す(2026-12-19 ユーザー指示)
$bLog.Visible = $false
$bReboot = New-Btn "再起動して続きから" 0 160
$bReboot.Visible = $false; $bReboot.BackColor = $COL.warn; $bReboot.ForeColor = [System.Drawing.Color]::White; $bReboot.FlatStyle = "Flat"
$cAuto = New-Object System.Windows.Forms.CheckBox
$cAuto.Text = "サインインしたら自動で起動する(手順8)"; $cAuto.Checked = $true; $cAuto.AutoSize = $true
$cAuto.Margin = New-Object System.Windows.Forms.Padding(0, 4, 0, 0); $topPanel.Controls.Add($cAuto)

$steps = Get-Steps
$script:Worker = $null
foreach ($s in $steps) {
  $i = $grid.Rows.Add()
  $grid.Rows[$i].Cells[1].Value = $s.No
  $grid.Rows[$i].Cells[2].Value = $s.Name
  $grid.Rows[$i].Cells[5].Value = $s.What
  if ($s.Req) {   # 必須の行はチェックボックスを出さず「必須」と書く(選ばなくても順番に進む)
    $tc = New-Object System.Windows.Forms.DataGridViewTextBoxCell; $grid.Rows[$i].Cells[0] = $tc
    $grid.Rows[$i].Cells[0].Value = "必須"; $grid.Rows[$i].Cells[0].ReadOnly = $true; $grid.Rows[$i].Cells[0].Style.ForeColor = $COL.info
    $grid.Rows[$i].DefaultCellStyle.BackColor = [System.Drawing.Color]::FromArgb(248, 250, 252)
  }
}

function Paint-Row([int]$r, [string]$state, [string]$detail) {
  $row = $grid.Rows[$r]
  $row.Cells[3].Value = $MARK[$state]; $row.Cells[4].Value = $detail
  $clr = $COL[$state]; if (-not $clr) { $clr = $COL.info }
  $row.Cells[3].Style.ForeColor = $clr; $row.Cells[3].Style.Font = $fontB
}

function Show-Summary {
  $req = @($steps | Where-Object { $_.Req })
  $done = 0; $first = $null
  foreach ($s in $req) {
    $st = $script:Now[$s.Key]
    if ($st -in @("ok", "warn", "skip")) { $done++ } elseif (-not $first) { $first = $s }
  }
  $Weights = $script:Rt.weights; $sum = 0; $got = 0
  foreach ($s in $req) { $wt = $Weights.($s.Key); $sum += $wt; if ($script:Now[$s.Key] -in @("ok", "warn", "skip")) { $got += $wt } }
  $script:DonePct = if ($sum) { [int](100 * $got / $sum) } else { 0 }
  $pbar.Value = [Math]::Min(100, $script:DonePct)
  $a = Get-AppUrls
  $urlBox.Text = if ($a) { "見積アプリのアドレス(この PC もほかの PC も同じ):  " + $a.Main } else { "アクセス URL: まだ出ていません(手順9で出ます)" }
  $state = Get-State
  $bReboot.Visible = [bool]$state.restart
  if ($state.restart) { $msg.ForeColor = $COL.warn; $msg.Text = "Windows の再起動が必要です。作業中のファイルを保存してから『再起動して続きから』を押してください。再起動のあと、この初期設定が自動で開いて続きから進みます。" }
  elseif ($first) {
    $msg.ForeColor = $COL.ng
    $how = if ($first.How) { "  直し方: " + $first.How } else { "" }
    $msg.Text = "全体 $($script:DonePct)% 済み。次は 手順$($first.No)『$($first.Name)』です。『もう一度 / 続きから』を押してください。$how"
  } else {
    $msg.ForeColor = $COL.ok; $msg.Text = "全体 100%。初期設定は終わりました。"
    if (-not $script:Worker -and -not $script:CloseTimer.Enabled -and -not $script:NoAutoClose) { $script:CloseLeft = 10; $script:CloseTimer.Start() }
  }
  $bLog.Visible = ($script:DonePct -lt 100 -or [bool]$first)
}

function Run-Check {
  $form.Cursor = "WaitCursor"; $bGo.Enabled = $false
  Update-PathEnv
  $script:Now = @{}
  for ($r = 0; $r -lt $steps.Count; $r++) {
    $k = $steps[$r].Key
    Paint-Row $r "wait" "調べています…"; [System.Windows.Forms.Application]::DoEvents()
    $res = Test-Step $k
    $script:Now[$k] = $res.State
    Paint-Row $r $res.State $res.Detail
    [System.Windows.Forms.Application]::DoEvents()
  }
  Show-Summary
  $form.Cursor = "Default"; $bGo.Enabled = $true
  Write-Log ("チェック: " + (($steps | ForEach-Object { $_.Key + "=" + $script:Now[$_.Key] }) -join " "))
}

function Start-Worker([string]$mode, [string[]]$keys) {
  if ($script:Worker -and -not $script:Worker.HasExited) { $msg.Text = "ターミナルで進めています。終わるまで待ってください(ターミナルの案内に従ってください)"; return }
  $pa = "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $PSScriptRoot 'setup_install.ps1')`" -Mode $mode"
  if ($keys.Count) { $pa += " -Items " + ($keys -join ",") }
  if (-not $cAuto.Checked) { $pa += " -NoAutostart" }
  $script:NoAutoClose = $false; $script:CloseTimer.Stop()
  $script:Worker = Start-Process powershell -ArgumentList $pa -PassThru
  $bGo.Enabled = $false
  $msg.ForeColor = $COL.run; $msg.Text = "ターミナルで進めています。ダウンロードや『はい/いいえ』の確認はターミナルに出ます。この画面は自動で更新されます。"
  $script:Timer.Start()
}

$script:Timer = New-Object System.Windows.Forms.Timer; $script:Timer.Interval = 1000
$script:Timer.Add_Tick({
  # ターミナルが書く進み具合を表に出す
  $st = Get-State
  for ($r = 0; $r -lt $steps.Count; $r++) {
    $k = $steps[$r].Key
    $x = $st.steps.$k
    if ($x -and $x.state -eq "run") { Paint-Row $r "run" ($x.detail + $(if ($st.now) { "  [" + $st.now + "]" } else { "" })) }
    elseif ($x -and $x.at) { if ($script:Now[$k] -ne $x.state -or $grid.Rows[$r].Cells[3].Value -eq $MARK.run) { $script:Now[$k] = $x.state; Paint-Row $r $x.state $x.detail } }
  }
  if ($st.pct -ne $null -and $script:Worker) { $pbar.Value = [Math]::Min(100, [int]$st.pct); $msg.ForeColor = $COL.run; $msg.Text = "全体 $($st.pct)%   $($st.pct_label)    (くわしくはターミナル)" }
  if ($script:Worker -and $script:Worker.HasExited) { $script:Timer.Stop(); $script:Worker = $null; Run-Check }
})

$bGo.Add_Click({
  $grid.EndEdit()
  $keys = @(); for ($r = 0; $r -lt $steps.Count; $r++) { if (-not $steps[$r].Req -and $grid.Rows[$r].Cells[0].Value -eq $true) { $keys += $steps[$r].Key } }
  Start-Worker "required" $keys      # 必須を順に → 印を付けた任意の物
})
$bLog.Add_Click({
  $lg = Get-ChildItem -LiteralPath $script:LogDir -Filter "worker_*.log" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
  if (-not $lg) { $lg = Get-Item -LiteralPath $script:LogFile -ErrorAction SilentlyContinue }
  if ($lg) { Start-Process notepad.exe -ArgumentList "`"$($lg.FullName)`"" } else { $msg.Text = "まだログがありません" }
})
# 100% になったら少し待って自動で閉じる(2026-12-19 ユーザー指示)。その間に『選ぶ』に印を付けたら閉じない
$script:CloseLeft = 0
$script:CloseTimer = New-Object System.Windows.Forms.Timer; $script:CloseTimer.Interval = 1000
$script:CloseTimer.Add_Tick({
  $script:CloseLeft--
  if ($script:CloseLeft -le 0) { $script:CloseTimer.Stop(); $form.Close(); return }
  $msg.Text = "全体 100%。初期設定は終わりました。$($script:CloseLeft) 秒後にこの画面を自動で閉じます(見積アプリはタスクトレイで動き続けます)。白銅・有料AI を入れる時は、表の『選ぶ』に印を付けてください(閉じるのを止めます)。"
})
$grid.Add_CurrentCellDirtyStateChanged({ if ($script:CloseTimer.Enabled) { $script:CloseTimer.Stop(); $script:NoAutoClose = $true; $msg.Text = "閉じるのを止めました。印を付けたら『もう一度 / 続きから』を押してください。" } })
$bReboot.Add_Click({
  # 再起動のあと、この初期設定を自動で開く(1回だけ)
  $gui = Join-Path $script:Prog "セットアップ\setup_gui.ps1"; if (-not (Test-Path -LiteralPath $gui)) { $gui = $PSCommandPath }
  Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce" -Name "MitsumoriSetup" -Value "powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -STA -File `"$gui`""
  Set-Restart $false
  shutdown.exe /r /t 15 /c "見積アプリの初期設定: 15秒後に再起動します。再起動のあと初期設定が自動で開きます"
  $form.Close()
})

function Test-NewSetup {
  # GitHub にもっと新しい初期設定があれば知らせる(古い zip や古いフォルダから開いた時のため)
  try {
    $r = Invoke-RestMethod -Uri "https://raw.githubusercontent.com/$script:RepoSlug/main/%E3%82%BB%E3%83%83%E3%83%88%E3%82%A2%E3%83%83%E3%83%97/runtime.json" -TimeoutSec 8
    if ($r -is [string]) { $r = $r.TrimStart([char]0xFEFF) | ConvertFrom-Json }
    if ($r.setup_version -and $r.setup_version -ne $script:Rt.setup_version) { return $r.setup_version }
  } catch { }
  return $null
}
$bNew = New-Btn "新しい初期設定で開き直す" 0 220
$bNew.Visible = $false; $bNew.BackColor = $COL.ng; $bNew.ForeColor = [System.Drawing.Color]::White; $bNew.FlatStyle = "Flat"
function Open-NewSetup {
  # GitHub から新しい初期設定を取ってきて開き直す。$true = 開き直した
  $boot = Join-Path $script:LogDir ("boot_" + (Get-Date -Format "HHmmss"))
  New-Item -ItemType Directory -Force -Path $boot | Out-Null
  $msg.ForeColor = $COL.run; $msg.Text = "新しい初期設定があるので、配布元から取ってきて開き直します…"; [System.Windows.Forms.Application]::DoEvents()
  & "$env:SystemRoot\System32\curl.exe" -L --fail --retry 3 -s -o "$boot\main.zip" "https://github.com/$script:RepoSlug/archive/refs/heads/main.zip"
  & "$env:SystemRoot\System32\tar.exe" -xf "$boot\main.zip" -C $boot
  $g = Get-ChildItem -LiteralPath $boot -Recurse -Filter "setup_gui.ps1" | Select-Object -First 1
  if ($g) { Start-Process powershell -ArgumentList "-NoProfile -ExecutionPolicy Bypass -STA -File `"$($g.FullName)`" -Fresh"; $form.Close(); return $true }
  return $false
}
$bNew.Add_Click({ if (-not (Open-NewSetup)) { $msg.ForeColor = $COL.ng; $msg.Text = "取ってこられませんでした。インターネットを確かめてください" } })
$form.Add_Shown({
  # 2026-12-19 ユーザー指示: 状態を調べる前に、初期設定が新しくなっていないかを先に確かめ、新しければ取ってきて開き直す(二度手間を省く)
  $form.Activate()
  $msg.ForeColor = $COL.run; $msg.Text = "初期設定が新しくなっていないか確かめています…"; [System.Windows.Forms.Application]::DoEvents()
  $nv = if ($Fresh) { $null } else { Test-NewSetup }
  if ($nv) {
    if (Open-NewSetup) { return }
    $bNew.Visible = $true; $msg.ForeColor = $COL.ng; $msg.Text = "新しい初期設定($nv)を取ってこられませんでした。この版($($script:Rt.setup_version))のまま調べます"
    [System.Windows.Forms.Application]::DoEvents()
  }
  Run-Check
  # 2026-12-19 ユーザー指示: 『もう一度 / 続きから』を押さなくても、開いたら必須の残りを自動で進める(1回だけ。止まった時に繰り返さない)
  $left = @($steps | Where-Object { $_.Req -and $script:Now[$_.Key] -notin @("ok", "warn", "skip") })
  $busy = $false
  try { $st0 = Get-State; if ($st0.running -and ((Get-Date) - (Get-Item -LiteralPath $script:StateFile).LastWriteTime).TotalMinutes -lt 10) { $busy = $true } } catch { }
  if ($busy) { $msg.ForeColor = $COL.run; $msg.Text = "別のターミナルで初期設定が進んでいます。その窓が終わるまで待ってください(この画面は閉じて構いません)" }
  if ($left.Count -and -not $script:AutoRan -and -not $busy) {
    $script:AutoRan = $true
    $msg.ForeColor = $COL.run; $msg.Text = "自動で始めます(手順$($left[0].No)『$($left[0].Name)』から)…"
    [System.Windows.Forms.Application]::DoEvents()
    Start-Worker "required" @()
  }
})
[void]$form.ShowDialog()
