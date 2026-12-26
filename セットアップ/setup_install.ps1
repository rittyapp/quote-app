# 初期設定の実行役(ターミナル)。setup_gui.ps1 から開く。2026-12-19 作り直し
#   -Mode required : 必須の手順 1→10 を順番に。できている手順は飛ばす。止まったら理由と手でやる方法を出して終わる(もう一度で続きから)
#   -Mode pick -Items a,b : 選んだ任意の項目だけ
param([string]$Mode = "required", [string]$Items = "", [switch]$NoAutostart)
. (Join-Path $PSScriptRoot "setup_common.ps1")
$Host.UI.RawUI.WindowTitle = "見積アプリの初期設定"
$tlog = Join-Path $script:LogDir ("worker_" + (Get-Date -Format "yyyyMMdd_HHmmss") + ".log")
try { Start-Transcript -LiteralPath $tlog -Append | Out-Null } catch { }
Update-PathEnv
$env:PYTHONUTF8 = "1"; $env:PYTHONIOENCODING = "utf-8"      # Python がファイルを UTF-8 で読むように(日本語の Windows は cp932 が既定)
if ((Test-Path -LiteralPath $script:OldRtDir) -and -not (Test-Path -LiteralPath $script:RtDir)) {
  New-Item -ItemType Directory -Force -Path $script:Prog | Out-Null
  Write-Host "前の場所の runtime を 【6】DATA の中へ移します…"; Move-Item -LiteralPath $script:OldRtDir -Destination $script:RtDir
}
New-Item -ItemType Directory -Force -Path $script:RtDir | Out-Null

function Ok([string]$t)   { Write-Host "   [OK] $t" -ForegroundColor Green }
function Bad([string]$t)  { Write-Host "   [!] $t" -ForegroundColor Red }
function Info([string]$t) { Write-Host "   $t" }
function Ask([string]$t)  { Write-Host ""; Write-Host "   ▶ $t" -ForegroundColor Yellow }

function Get-Pack([string]$k) {
  # 持ち運び版をダウンロード(途中から再開・5回まで再試行)→ ハッシュ確認 → 展開。$true = できた
  $info = $script:Rt.$k
  $dl = Join-Path $script:RtDir "_download"; New-Item -ItemType Directory -Force -Path $dl | Out-Null
  $fname = if ($info.file) { $info.file } else { [IO.Path]::GetFileName(([Uri]$info.url).AbsolutePath) }
  $file = Join-Path $dl $fname
  $useHash = [bool]$info.sha256
  for ($try = 1; $try -le 2; $try++) {
    $okHash = (Test-Path -LiteralPath $file) -and $useHash -and ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -eq $info.sha256.ToUpper())
    if (-not $okHash) {
      Info "ダウンロード: $($info.name)  約$($info.mb)MB(回線によって数分かかります。途中で切れても続きから取り直します)"
      Set-State $k "run" "ダウンロード中(約$($info.mb)MB)" $info.name
      & "$env:SystemRoot\System32\curl.exe" -L --fail --retry 5 --retry-delay 5 -C - --progress-bar -o $file $info.url
      if ($LASTEXITCODE -eq 33 -or $LASTEXITCODE -eq 36) { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue; & "$env:SystemRoot\System32\curl.exe" -L --fail --retry 5 --retry-delay 5 --progress-bar -o $file $info.url }
      if ($LASTEXITCODE -ne 0) { Bad "ダウンロードできませんでした(curl 終了コード $LASTEXITCODE)。ネットワーク・社内のフィルタで github.com が開けるか確かめてください"; continue }
      if ($useHash -and (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $info.sha256.ToUpper()) {
        Bad "ダウンロードしたファイルが壊れています(ハッシュが違う)。もう一度取り直します"
        Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue; continue
      }
    }
    $dest = if ($info.dest) { Join-Path $script:RtDir $info.dest } else { $script:RtDir }
    $top = if ($info.dest) { $dest } else { Join-Path $script:RtDir "python" }
    if (Test-Path -LiteralPath $top) { Remove-Item -LiteralPath $top -Recurse -Force -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    if ($script:PctNow) { Set-Pct ([int]($script:PctNow.From + ($script:PctNow.To - $script:PctNow.From) * 0.6)) ($script:PctNow.Label + "(展開中)") }
    Info "展開しています…"
    Set-State $k "run" "展開中" $info.name
    & "$env:SystemRoot\System32\tar.exe" -xf $file -C $dest
    if (Test-Path -LiteralPath (RtExe $k)) {
      if ($info.signer) {      # ハッシュの代わりに、作った会社の署名を確かめる
        $sg = Get-AuthenticodeSignature -LiteralPath (RtExe $k)
        if ($sg.Status -ne "Valid" -or $sg.SignerCertificate.Subject -notlike "*$($info.signer)*") {
          Bad "署名を確かめられませんでした($($sg.Status))。取り直します"; Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue; continue
        }
        Ok "署名を確かめました: $($info.signer)"
      }
      Ok "$($info.name) を入れました"; return $true
    }
    Bad "展開できませんでした(tar 終了コード $LASTEXITCODE)。ウイルス対策ソフトが止めていないか確かめてください"
  }
  return $false
}

function Do-Step([string]$k) {
  switch ($k) {
    "check" { }   # 確かめるだけ
    "git" { [void](Get-Pack "git") }
    "program" {
      $git = Git-Exe
      if (-not $git) { Bad "Git がありません(手順2)"; break }
      $url = "https://github.com/$script:RepoSlug.git"
      if (Test-Path -LiteralPath (Join-Path $script:Prog ".git")) {
        Info "配布元の新しい版を取ってきます…"; & $git -C $script:Prog fetch origin; & $git -C $script:Prog merge --ff-only origin/main
        if ($LASTEXITCODE -ne 0) { Info "この PC でプログラムが書き換えられていたので、配布元の版に戻します(データはそのまま)"; & $git -C $script:Prog reset -q --hard origin/main }
        break
      }
      # 【6】DATA に runtime(手順2の Git)が先にあるので、空のフォルダへの clone ではなく、その場で GitHub の版にする(データ・runtime はそのまま)
      New-Item -ItemType Directory -Force -Path $script:Prog | Out-Null
      Info "配布元からプログラムを取ってきます: $url → $script:Prog"
      & $git -C $script:Prog init -q -b main
      & $git -C $script:Prog remote remove origin 2>$null
      & $git -C $script:Prog remote add origin $url
      & $git -C $script:Prog fetch origin
      if ($LASTEXITCODE -ne 0) { Bad "取ってこられませんでした。リポジトリが非公開なら、任意の『配布元ログイン』を先に実行してください"; break }
      & $git -C $script:Prog checkout -q -f -B main origin/main
      & $git -C $script:Prog branch -q --set-upstream-to=origin/main main
    }
    "python" {
      $rp = RtExe "python"
      if (-not (Test-Py $rp)) {
        if (Test-Path -LiteralPath $rp) {
          Bad ("持ち運び版の Python が動きません: " + (Why-Py $rp))
          Info "入れ直します…"
          Remove-Item -LiteralPath (Join-Path $script:RtDir "python") -Recurse -Force -ErrorAction SilentlyContinue
          Remove-Item -LiteralPath (Join-Path $script:RtDir "_download") -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (-not (Sys-Py)) { [void](Get-Pack "python") }
        if ((Test-Path -LiteralPath $rp) -and -not (Test-Py $rp)) {
          Bad ("入れ直しても動きません: " + (Why-Py $rp))
          Remove-Item -LiteralPath (Join-Path $script:RtDir "python") -Recurse -Force -ErrorAction SilentlyContinue   # 見積アプリが動かない方を使わないように消す
          if (-not (Sys-Py)) {
            Info "Python の公式のインストーラー(winget)で入れます(この PC のユーザーだけ。管理者は要りません)…"
            $wg = Find-Cmd "winget"
            if ($wg) { & $wg install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements --disable-interactivity; Update-PathEnv }
            else { Bad "winget がありません。https://www.python.org/downloads/ から Python 3.12 を入れてください(Add python.exe to PATH に印)" }
          }
        }
      }
      $py = Py-Exe
      if (-not $py) { Bad "使える Python がありません"; break }
      Ok "使う Python: $py"
      & $py -m pip --version *> $null
      if ($LASTEXITCODE -ne 0) { Info "pip を用意します…"; & $py -m ensurepip --upgrade }
      $req = Join-Path $script:Prog "requirements.txt"
      $user = if ($script:IsDev) { @("--user") } else { @() }
      for ($i = 1; $i -le 3; $i++) {
        Info "部品を入れます($i 回目。PDF・OCR の部品は大きいので数分かかります)…"
        Set-State "python" "run" "部品を入れています($i 回目)" "pip install"
        if ($script:PctNow) { Set-Pct ([int]($script:PctNow.From + ($script:PctNow.To - $script:PctNow.From) * 0.4)) ($script:PctNow.Label + "(部品を入れています)") }
        & $py -m pip install --disable-pip-version-check --no-warn-script-location @user -r $req
        if ($LASTEXITCODE -eq 0) { break }
        Bad "途中で失敗しました。少し待ってもう一度…"; Start-Sleep -Seconds 5
      }
      # 読み込むと Python ごと落ちる部品がないか(2026-12-19: 0xC0000005 で落ちた PC があった)
      $chk = Join-Path $script:Prog "tools\check_env.py"
      $j = $null; try { $j = (Invoke-Cap $py "`"$chk`" --json" 600).Out | ConvertFrom-Json } catch { }
      if ($j -and $j.crash.Count) {
        Bad ("読み込むと Python が落ちる部品があります: " + ($j.crash -join ", "))
        Info "よくある原因は『Visual C++ 再頒布可能パッケージ』が無い事です。Microsoft の公式の物を入れます(管理者の確認が出たら『はい』)…"
        $wg = Find-Cmd "winget"
        if ($wg) { & $wg install -e --id Microsoft.VCRedist.2015+.x64 --accept-package-agreements --accept-source-agreements --disable-interactivity }
        $j = $null; try { $j = (Invoke-Cap $py "`"$chk`" --json" 600).Out | ConvertFrom-Json } catch { }
        if ($j -and $j.crash.Count) {
          $opt = @($j.rows | Where-Object { $_.crash -and -not $_.must })
          foreach ($o in $opt) {
            $name = ($o.pip -split "[<>= ]")[0]
            Info "任意の部品 $name は、この PC では動かないので外します(OCR の一部が使えなくなるだけで、見積アプリは動きます)"
            & $py -m pip uninstall -y $name
          }
          $must = @($j.rows | Where-Object { $_.crash -and $_.must } | ForEach-Object { $_.pip })
          if ($must.Count) { Bad ("必須の部品が落ちます: " + ($must -join ", ") + "。この表示を担当(Claude)に知らせてください(アプリの修正が必要です)") }
        } else { Ok "直りました" }
      }
      & $py $chk
    }
    "opencode" {
      if (-not (OC-Exe)) { if (-not (Get-Pack "opencode")) { break } }
      $oc = OC-Exe
      $m = $script:Rt.opencode_test_model
      Info "OpenCode が無料モデル($m)で返事をするか確かめます(1〜2分)…"
      Set-State "opencode" "run" "動作テスト中" "OpenCode"
      $r = Invoke-Cap $oc "run --model $m `"Reply with only the word OK`"" 240 $env:TEMP
      if (($r.Out + $r.Err) -match "\bOK\b") { Ok "OpenCode が返事をしました"; Set-State "opencode_test" "ok" $m }
      else {
        $why = (($r.Err + " " + $r.Out).Trim() -replace "\s+", " "); if ($why.Length -gt 160) { $why = $why.Substring(0, 160) + "…" }
        Bad "返事がありませんでした: $why"
        Info "無料モデルは混んでいると返事をしない事があります。見積アプリは動くので先へ進みます(常駐モニターで別の無料モデルを選べます)"
        Set-State "opencode_test" "ng" "返事なし($m)"
      }
    }
    "folders" {
      foreach ($f in @("【1】見積もり前", "【2】見積もり中", "【3】見積もり済み", "【5】仕入れ見積もり")) { New-Item -ItemType Directory -Force -Path (Join-Path $script:BaseDir $f) | Out-Null }
      if (-not (@("【4】材料見積もり", "【4】提出用見積もり", "【4】見積もり") | Where-Object { Test-Path -LiteralPath (Join-Path $script:BaseDir $_) })) {
        New-Item -ItemType Directory -Force -Path (Join-Path $script:BaseDir "【4】材料見積もり") | Out-Null }
      foreach ($f in @("db", "logs", "market")) { New-Item -ItemType Directory -Force -Path (Join-Path $script:Prog $f) | Out-Null }
      # フォルダに見積アプリのアイコンを付けて目立たせる(場所は相対で書くので、フォルダごと動かしても付いたまま)
      try {
        $ini = Join-Path $script:BaseDir "desktop.ini"
        if (Test-Path -LiteralPath $ini) { (Get-Item -LiteralPath $ini -Force).Attributes = "Normal" }
        [IO.File]::WriteAllText($ini, "[.ShellClassInfo]`r`nIconResource=【6】DATA\tools\tray\app.ico,0`r`nInfoTip=見積アプリ(自動見積もり作成)。図面は【1】に入れる`r`n", [Text.Encoding]::Unicode)
        (Get-Item -LiteralPath $ini -Force).Attributes = "Hidden,System"
        (Get-Item -LiteralPath $script:BaseDir).Attributes = "ReadOnly,Directory"
      } catch { }
      if ($script:DeskLink) {
        try { $ws = New-Object -ComObject WScript.Shell; $l = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "自動見積もり作成.lnk")); $l.TargetPath = $script:BaseDir; $l.IconLocation = (Join-Path $script:Prog "tools\tray\app.ico"); $l.Save() } catch { }
      }
    }
    "firewall" {
      Ask "次に『このアプリがデバイスに変更を加えることを許可しますか?』という画面が出ます。→『はい』を押してください"
      Info "(ほかの PC からこの PC の見積アプリを開けるようにします。社内のネットワークだけ。インターネットには公開しません)"
      Start-Sleep -Seconds 2
      $cmd = "Remove-NetFirewallRule -DisplayName '$script:FwName' -ErrorAction SilentlyContinue; New-NetFirewallRule -DisplayName '$script:FwName' -Direction Inbound -Protocol TCP -LocalPort $script:Ports -Action Allow -Profile Private,Domain | Out-Null; Remove-NetFirewallRule -DisplayName '見積アプリ(UDP 8765 サーバー探し)' -ErrorAction SilentlyContinue; New-NetFirewallRule -DisplayName '見積アプリ(UDP 8765 サーバー探し)' -Direction Inbound -Protocol UDP -LocalPort 8765 -Action Allow -Profile Private,Domain | Out-Null"
      $enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
      try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "-NoProfile -EncodedCommand $enc" } catch { Bad "『いいえ』が押されたか、管理者の権限がありません" }
    }
    "autostart" {
      if ($NoAutostart) { Set-State "autostart" "skip" "使わない(選ばなかった)"; Info "自動起動は使いません"; break }
      $bat = Join-Path $script:Prog "見積アプリ常駐.bat"
      $body = "@echo off`r`nrem 見積アプリをタスクトレイで起動(初期設定で作成)`r`ncall `"$bat`"`r`n"
      [IO.File]::WriteAllBytes($script:StartupBat, [Text.Encoding]::GetEncoding(932).GetBytes($body))
    }
    "techs" {
      $py = Py-Exe
      if (-not $py) { Bad "Python がありません(手順4)"; break }
      $d = Join-Path $script:Prog "テックス自動入力\DATA"
      Info "テックス入力(TechsInput.exe)を作ります。部品を入れて組み立てます(2〜5分)…"
      $env:PYTHONUTF8 = "1"
      $user = if ($script:IsDev) { @("--user") } else { @() }
      & $py -m pip install --disable-pip-version-check --no-warn-script-location -q @user --upgrade pyinstaller pywinauto pillow
      if ($LASTEXITCODE -ne 0) { Bad "部品(pyinstaller・pywinauto)を入れられませんでした。ネットワークを確かめて、もう一度"; break }
      $w = Join-Path $env:TEMP "TechsInput_build"; $out = Join-Path $env:TEMP "TechsInput_dist"
      if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Recurse -Force -ErrorAction SilentlyContinue }
      if ($script:PctNow) { Set-Pct ([int]($script:PctNow.From + ($script:PctNow.To - $script:PctNow.From) * 0.4)) ($script:PctNow.Label + "(組み立て中)") }
      & $py -m PyInstaller --noconfirm --clean --onedir --windowed --exclude-module numpy --name TechsInput --distpath $out --workpath $w --specpath $w `
        --paths (Join-Path $d "app") --hidden-import pywinauto.keyboard --hidden-import pywinauto.mouse --hidden-import pywinauto.controls.hwndwrapper `
        --hidden-import guard --hidden-import remote --collect-submodules comtypes (Join-Path $d "app\main.py")
      $built = Join-Path $out "TechsInput\TechsInput.exe"
      if (-not (Test-Path -LiteralPath $built)) { Bad "組み立てに失敗しました(上のターミナルの最後の数行を担当に知らせてください)"; break }
      Get-Process TechsInput -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
      $bin = Join-Path $d "bin\TechsInput"
      New-Item -ItemType Directory -Force -Path $bin | Out-Null
      & robocopy (Join-Path $out "TechsInput") $bin /MIR /R:3 /W:2 /NFL /NDL /NP /NJH /NJS | Out-Null
      if ($LASTEXITCODE -ge 8) { Bad "コピーできませんでした: $bin"; break }
      [IO.File]::WriteAllText((Join-Path $bin "build.txt"), "built $(Get-Date -Format s) on $env:COMPUTERNAME / supports TECHSINPUT_DATA, --file, --result, --url, --register`r`n")
      foreach ($f in @("入力フォルダ", "済フォルダ")) { New-Item -ItemType Directory -Force -Path (Join-Path $script:Prog "テックス自動入力\$f") | Out-Null }
      Ok "TechsInput.exe を作りました: $bin"
      Info "テックスを使う PC は、見積アプリの 設定 →「テックス見積入力」→「登録用の bat をダウンロード」を1回実行してください"
    }
    "app" {
      $a = Get-AppUrls
      if (-not $a) {
        Info "見積アプリを起動します(タスクトレイ。初回は1分ほどかかります)…"
        Start-Process -FilePath (Join-Path $script:Prog "見積アプリ常駐.bat") -WorkingDirectory $script:Prog -WindowStyle Minimized
        for ($t = 0; $t -lt 90 -and -not $a; $t++) {
          Start-Sleep -Seconds 2; Write-Host -NoNewline "."; $a = Get-AppUrls
          if ($script:PctNow) { Set-Pct ([int]($script:PctNow.From + ($script:PctNow.To - $script:PctNow.From) * [Math]::Min(0.9, $t / 60))) ($script:PctNow.Label + "(起動を待っています)") }
        }
        Write-Host ""
      }
      if (-not $a) { Bad "3分待っても起動を確かめられませんでした。タスクトレイの「見」アイコン → 常駐モニター → ログ を見てください"; break }
      $txt = "見積アプリのアドレス(" + (Get-Date -Format "yyyy/MM/dd HH:mm") + " $env:COMPUTERNAME)`r`n`r`nほかの PC のブラウザで開く:`r`n" + (($a.Urls | ForEach-Object { "  $_" }) -join "`r`n") + "`r`n`r`nこの PC(サーバー)でも同じアドレスで開いてください(ショートカットをまねても、ほかの PC で開けるように)`r`n"
      [IO.File]::WriteAllText((Join-Path $script:BaseDir "アクセスURL.txt"), $txt, (New-Object Text.UTF8Encoding($true)))
      $desk = [Environment]::GetFolderPath("Desktop")
      # ショートカットは PC 名のアドレス(IP が変わっても開ける)。デスクトップと 自動見積もり作成 フォルダに置く
      $sc = "[InternetShortcut]`r`nURL=$($a.Main)/`r`n"
      # 2026-12-19 ユーザー指示: フォルダ(【1】〜【6】)の横に「見積本体起動」と「自動見積もり（クライアント接続）」の2つだけ置く
      # フォルダの横に「見積本体起動」(サーバーとして起動。フォルダごと動かしても動くように、自分の場所から 【6】DATA を探す)
      $sv = "@echo off`r`nrem 見積アプリの本体(サーバー)をタスクトレイで起動します。ほかの PC は『自動見積もり（クライアント接続）』で開きます`r`ncall `"%~dp0【6】DATA\見積アプリ常駐.bat`"`r`n"
      [IO.File]::WriteAllBytes((Join-Path $script:BaseDir "見積本体起動.bat"), [Text.Encoding]::GetEncoding(932).GetBytes($sv))
      $cli = "自動見積もり（クライアント接続）.url"
      [IO.File]::WriteAllText((Join-Path $script:BaseDir $cli), $sc, [Text.Encoding]::ASCII)
      if ($script:BaseDir -notlike ($desk + "*")) { [IO.File]::WriteAllText((Join-Path $desk $cli), $sc, [Text.Encoding]::ASCII) }   # フォルダがデスクトップに無い時だけ、デスクトップにも
      foreach ($old in @((Join-Path $desk "見積アプリ.url"), (Join-Path $desk "自動見積もり.url"), (Join-Path $script:BaseDir "自動見積もり.url"))) { Remove-Item -LiteralPath $old -ErrorAction SilentlyContinue }
      Remove-Item -LiteralPath (Join-Path $desk "見積アプリの初期設定.lnk") -ErrorAction SilentlyContinue   # フォルダを動かすと切れるので作らない(初期設定は【6】DATA の 自動見積もりアプリサーバー初期設定.bat)
      Ok "$script:BaseDir に『見積本体起動』と『自動見積もり（クライアント接続）』を置きました(クライアント接続は PC 名のアドレスなので IP が変わっても開けます)"
      Write-Host ""
      Write-Host "   見積アプリのアドレス(この PC もほかの PC も同じ):" -ForegroundColor Green
      foreach ($u in $a.Urls) { Write-Host "      $u" -ForegroundColor Green }
      Start-Process $a.Main
    }
    # ───── 任意 ─────
    "hakudo" {
      $a = Get-AppUrls
      if (-not $a) { Bad "先に見積アプリを起動してください(手順9)"; break }
      Ask "ブラウザで『アカウント設定』を開きます。白銅のメールアドレスとパスワードを入れて『ログインして保存』を押してください"
      Start-Process ($a.Main + "/accounts#hk")
    }
    "claude" {
      if (-not (Find-Cmd "claude")) { Info "Claude Code を入れます(公式のインストーラー)…"; powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://claude.ai/install.ps1 | iex"; Update-PathEnv }
      $c = Find-Cmd "claude"
      if (-not $c) { Bad "入りませんでした。手で入れる方法: https://docs.claude.com/ja/docs/claude-code/setup"; break }
      if (-not (Test-Path "$env:USERPROFILE\.claude\.credentials.json")) {
        Ask "Claude Code にログインします"
        Info "1. このあと Claude Code が開きます。最初の質問は Enter で進めて構いません"
        Info "2. ログイン方法は『Claude アカウント(Pro / Max)』→ ブラウザでログイン"
        Info "3. 入力欄が出たら /exit と入れると、ここに戻ります"
        Read-Host "   準備ができたら Enter"
        & $c
      }
    }
    "agy" {
      if (-not (Find-Cmd "agy")) { Info "Antigravity CLI(agy)を入れます(Google の公式インストーラー)…"; powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://antigravity.google/cli/install.ps1 | iex"; Update-PathEnv }
      $c = Find-Cmd "agy"
      if (-not $c) { Bad "入りませんでした。手で入れる方法: https://antigravity.google/"; break }
      Ask "agy にログインします(Google アカウント)。APIキーを使う時は、ターミナルで setx GEMINI_API_KEY `"キー`" を実行すれば、ログインはいりません"
      $y = Read-Host "   今 agy を開いてログインしますか? [y/N](終わったら /exit で戻る)"
      if ($y -match "^[yY]") { & $c }
    }
    "gemini" {
      if (-not (Find-Cmd "npm.cmd")) {
        $wt = Find-Cmd "winget"
        if (-not $wt) { Bad "Node.js が無く、winget もありません。https://nodejs.org/ja から LTS を入れてください"; break }
        Info "Node.js を入れます(winget。管理者の確認が出たら『はい』)…"
        & $wt install -e --id OpenJS.NodeJS.LTS --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -in @(3010, 1641, -1978334967, -1978334966)) { Set-Restart $true; Bad "Windows の再起動が必要です。初期設定の画面の『再起動して続きから』を押してください"; break }
        Update-PathEnv
      }
      $npm = Find-Cmd "npm.cmd"
      if (-not $npm) { Ask "Node.js は入りましたが、この窓からは見えません。初期設定の画面の『開き直す』を押してから、もう一度選んでください"; break }
      & $npm install -g "@google/gemini-cli"; Update-PathEnv
      $c = Find-Cmd "gemini.cmd"; if (-not $c) { $c = Find-Cmd "gemini" }
      if ($c -and -not (Test-Path "$env:USERPROFILE\.gemini\oauth_creds.json")) {
        Ask "Gemini CLI が開きます。『Login with Google』でログイン → 終わったら /quit"
        Read-Host "   準備ができたら Enter"; & $c
      }
    }
    "reset" {
      if ($script:IsDev) { Bad "NAS の開発用フォルダは戻しません"; break }
      $git = Git-Exe
      Info "プログラムを 配布元の版に戻します(この PC でプログラムを書き換えた分は消えます。データはそのまま)"
      & $git -C $script:Prog fetch origin
      & $git -C $script:Prog reset --hard "@{u}"
      if ($LASTEXITCODE -eq 0) { Ok "戻しました。見積アプリを再起動してください(トレイ → 再起動)" } else { Bad "戻せませんでした" }
    }
    "gh" {
      if (-not (Test-Path -LiteralPath (RtExe "gh"))) { if (-not (Get-Pack "gh")) { break } }
      $gh = RtExe "gh"
      Ask "配布元にログインします。下に出る8桁のコードを、開いたブラウザに入れて『Authorize』"
      & $gh auth login --hostname github.com --git-protocol https --web
      & $gh auth setup-git
    }
  }
}

# ───────── 実行 ─────────
$steps = Get-Steps
$names = @{}; foreach ($s in $steps) { $names[$s.Key] = $s }
$blocking = @("check", "git", "program", "python", "app")
if ($Mode -eq "required") { $list = @($steps | Where-Object { $_.Req } | ForEach-Object { $_.Key }) + @($Items -split "," | Where-Object { $_ }) }   # 選んだ任意の物は必須の後に
else { $list = @($Items -split "," | Where-Object { $_ }) }
Set-Restart $false
# 前回途中で閉じた時の「実行中」の印を消す(表に古い「実行中」が残らないように)
$st0 = Get-State
foreach ($pr in @($st0.steps.PSObject.Properties)) { if ($pr.Value.state -eq "run") { Set-State $pr.Name "wait" "" } }
$stopped = $null
$n = 0
$Weights = $script:Rt.weights
$tot = 0; foreach ($k in $list) { $wt = $Weights.$k; if (-not $wt) { $wt = 10 }; $tot += $wt }
$doneW = 0
Write-Host "見積アプリの初期設定  版 $($script:Rt.setup_version)   入れる場所: $script:BaseDir" -ForegroundColor Cyan
foreach ($k in $list) {
  $n++
  $s = $names[$k]
  $wt = $Weights.$k; if (-not $wt) { $wt = 10 }
  $pct = [int](100 * $doneW / $tot)
  $script:PctNow = @{ From = $pct; To = [int](100 * ($doneW + $wt) / $tot); Label = "手順 $n/$($list.Count) $($s.Name)" }
  Set-Pct $pct $script:PctNow.Label
  Write-Host ""
  Write-Host ("==== 全体 {0,3}%   [{1}/{2}] {3} ====" -f $pct, $n, $list.Count, $s.Name) -ForegroundColor Cyan
  $doneW += $wt
  if ($k -eq "app") {
    # 旋盤モードの初期設定から始めた時(1日以内)は、見積アプリの最初の起動で旋盤モードになる印を置く(2026-12-26)
    $lm = Join-Path $script:LogDir "lathe_mode.txt"
    if (Test-Path -LiteralPath $lm) {
      if ((Get-Item -LiteralPath $lm).LastWriteTime -gt (Get-Date).AddDays(-1)) {
        New-Item -ItemType Directory -Force -Path (Join-Path $script:Prog "db") | Out-Null
        [IO.File]::WriteAllText((Join-Path $script:Prog "db\first_mode.txt"), "lathe", (New-Object Text.UTF8Encoding($false)))
        Info "旋盤モードで始まるようにしました"
      }
      Remove-Item -LiteralPath $lm -ErrorAction SilentlyContinue
    }
  }
  $r = Test-Step $k
  if ($r.State -eq "ok" -and $k -ne "check" -and -not ($k -eq "program" -and $Mode -ne "required")) { Ok "できています: $($r.Detail)"; Set-State $k "ok" $r.Detail; continue }
  if ($k -eq "check" -and $r.State -eq "ok") { Ok $r.Detail; Set-State $k "ok" $r.Detail; continue }
  Set-State $k "run" "実行中" $s.Name
  Write-Log "実行: $k"
  try { Do-Step $k } catch { Bad ("想定外のエラー(初期設定の修正が必要です): " + $_.Exception.Message); Write-Log ("エラー " + $k + ": " + $_.Exception.Message) }
  $r = Test-Step $k
  Set-State $k $r.State $r.Detail
  Write-Log ("結果 " + $k + ": " + $r.State + " " + $r.Detail)
  if ($r.State -in @("ok", "skip")) { Ok $r.Detail; continue }
  if ($r.State -eq "warn" -or $r.State -eq "info") { Write-Host "   [注意] $($r.Detail)" -ForegroundColor Yellow; continue }
  Bad $r.Detail
  if ($Mode -eq "required" -and $blocking -contains $k) { $stopped = $s; break }
}

Write-Host ""
if (-not $stopped) { Set-Pct 100 "終わりました。閉じて構いません"; Write-Host "==== 全体 100% ====" -ForegroundColor Green }
if ($stopped) {
  Write-Host "==== 手順 $($stopped.No)『$($stopped.Name)』で止まりました ====" -ForegroundColor Red
  Write-Host "   止まった理由: $((Get-State).steps.($stopped.Key).detail)"
  if ($stopped.How) { Write-Host "   直し方:       $($stopped.How)" }
  Write-Host "   直したら、初期設定の画面で『もう一度 / 続きから』を押してください(できた所は飛ばします)" -ForegroundColor Yellow
} elseif ((Get-State).restart) {
  Write-Host "==== Windows の再起動が必要です ====" -ForegroundColor Yellow
  Write-Host "   初期設定の画面の『再起動して続きから』を押すと、再起動のあと自動で初期設定が開きます"
} else {
  Write-Host "==== 初期設定は終わりました ====" -ForegroundColor Green
  $fa = Get-AppUrls
  if ($fa) { Write-Host "   見積アプリのアドレス: $($fa.Main)   (デスクトップの『自動見積もり』からも開けます)" -ForegroundColor Green }
  Write-Host ""
  Write-Host "   ★ このターミナルと、初期設定の画面は閉じてください。見積アプリはタスクトレイで動き続けます。" -ForegroundColor Yellow
}
Write-Host "   記録: $tlog"
try { Stop-Transcript | Out-Null } catch { }
Read-Host "Enter で閉じます"
