"""解析AI(Claude・Gemini・ChatGPT)を入れてログインするまでを、サーバーPCのターミナルで案内する(2026-12-24 ユーザー指示)

- 実行するのは、下の表に書いてある公式のコマンドだけ。画面から届いた文字はコマンドに入れない(key と act は表で引く)
- 流れ: 入っていなければ公式のコマンドで入れる → 続けてログイン → だめなら公式ページとWindowsの使い方ページを案内
- パスワード・APIキーは、開いたターミナルとブラウザーで人が入れる。アプリは受け取らず、保存も記録もしない"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

SPEC = {
    "claude": {
        "name": "Claude", "exe": "claude",
        "install": "irm https://claude.ai/install.ps1 | iex",
        "where": [r"$env:USERPROFILE\.local\bin\claude.exe"],
        "login": ["auth", "login"], "check": ["auth", "status", "--text"],
        "login_hint": ["ブラウザーが開きます。Claude の有料プラン(Pro・Max など)のアカウントでログインしてください。",
                       "ブラウザーに番号が出た時は、この画面に貼り付けて Enter を押します。"],
        "need": "Claude の有料プラン(Pro・Max・Team など)のアカウント。無料プランでは使えません",
        "links": [["公式の入れ方", "https://code.claude.com/docs/en/setup"], ["Windows での使い方", "https://code.claude.com/docs/en/setup#set-up-on-windows"],
                  ["ターミナルが初めての人向け", "https://code.claude.com/docs/en/terminal-guide"], ["うまく入らない時", "https://code.claude.com/docs/en/troubleshoot-install"]]},
    "gemini": {
        "name": "Gemini(agy)", "exe": "agy",
        "install": "irm https://antigravity.google/cli/install.ps1 | iex",
        "where": [r"$env:LOCALAPPDATA\agy\bin\agy.exe"],
        "login": [], "check": [],
        "login_hint": ["agy が起動します。「Google OAuth」を選ぶとブラウザーが開くので、Google のアカウントでログインしてください。",
                       "終わったら /quit と入れるか、この画面を閉じてください。"],
        "need": "Google のアカウント(または有料の APIキー)",
        "links": [["公式の入れ方(Windows も同じページ)", "https://antigravity.google/docs/cli/install"], ["使い方の練習ページ", "https://codelabs.developers.google.com/antigravity-cli-hands-on"]]},
    "chatgpt": {
        "name": "ChatGPT(Codex)", "exe": "codex",
        "install": "irm https://chatgpt.com/codex/install.ps1 | iex",
        "where": [r"$env:LOCALAPPDATA\Programs\OpenAI\Codex\bin\codex.exe"],
        "login": ["login"], "check": ["login", "status"],
        "login_hint": ["ブラウザーが開きます。ChatGPT のアカウントでログインしてください。"],
        "need": "ChatGPT のアカウント",
        "links": [["公式の入れ方", "https://developers.openai.com/codex/cli"], ["Windows での使い方", "https://developers.openai.com/codex/windows"]]},
    "opencode": {
        "name": "OpenCode", "exe": "opencode", "install": None, "where": [],
        "login": ["auth", "login"], "check": ["auth", "list"],
        "login_hint": ["ここで入れるのは OpenCode 用のキーです。Claude のアカウントのログインではありません(Claude は、アカウント設定の Claude の欄から)。"],
        "logout": ["auth", "logout"],
        "need": "無料モデルを使う間は、ログインもキーも要りません",
        "links": [["公式の説明", "https://opencode.ai/docs/"]]},
}
ACTS = ("setup", "login", "logout")


def view(key: str) -> dict:
    """画面に出す分(コマンド・要る物・リンク)"""
    s = SPEC[key]
    return {"name": s["name"], "install": s["install"], "need": s["need"], "links": s["links"]}


def _q(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def script(key: str, act: str, exe: Optional[str] = None) -> str:
    """ターミナルで動かす PowerShell の中身。exe = 見つかっているプログラムの場所(無ければ入れてから探す)"""
    s, out = SPEC[key], []
    p = out.append
    links = [f"Write-Host {_q('   ' + t + ': ' + u)}" for t, u in s["links"]]
    p("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8")
    p("$ErrorActionPreference = 'Continue'")
    p("Set-Location -LiteralPath $env:USERPROFILE")
    p("function Show-Help2 {")
    p("  Write-Host ''; Write-Host '次の公式ページを確認してください' -ForegroundColor Yellow")
    out.extend("  " + x for x in links)
    p("  $a = Read-Host '今すぐ公式ページを開く時は y を入れて Enter(開かない時は Enter だけ)'")
    p(f"  if ($a -eq 'y') {{ Start-Process {_q(s['links'][0][1])} }}")
    p("}")
    p(f"$exe = {_q(exe) if exe else '$null'}")
    p("function Find-Exe {")
    p("  $env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User') + ';' + $env:Path")
    for w in s["where"]:
        p(f'  if (Test-Path -LiteralPath "{w}") {{ return "{w}" }}')
    p(f"  $c = Get-Command {s['exe']} -ErrorAction SilentlyContinue | Select-Object -First 1")
    p("  if ($c) { return $c.Source }")
    p("  return $null")
    p("}")
    if s["install"]:
        p("if (-not $exe) { $exe = Find-Exe }")
        p("if (-not $exe) {")
        p(f"  Write-Host {_q('【1】' + s['name'] + ' を入れます(公式のコマンド)')} -ForegroundColor Cyan")
        p(f"  Write-Host {_q('   ' + s['install'])}")
        p(f"  powershell -NoProfile -ExecutionPolicy Bypass -Command {_q(s['install'])}")     # 別の powershell で(入れる側が exit しても、この案内は続く)
        p("  $exe = Find-Exe")
        p("}")
    p("if (-not $exe) {")
    p(f"  Write-Host {_q(s['name'] + ' が見つかりません。入れられなかったようです。')} -ForegroundColor Yellow")
    p("  Show-Help2; return")
    p("}")
    p(f"Write-Host ({_q(s['name'] + ' の場所: ')} + $exe)")
    if act == "logout":
        p("Write-Host '消すサービスを選んでください。' -ForegroundColor Cyan")
        p("& $exe " + " ".join(s["logout"]))
        p("& $exe " + " ".join(s["check"]))
        p("Write-Host '終わったら、この画面は閉じてください。'; return")
        return "\r\n".join(out) + "\r\n"
    p("Write-Host ''")
    p(f"Write-Host {_q('【2】' + s['name'] + ' にログインします。')} -ForegroundColor Cyan")
    for h in s["login_hint"]:
        p(f"Write-Host {_q('   ' + h)}")
    p("Write-Host ''")
    p("& $exe " + " ".join(s["login"]))
    if s["check"]:
        p("Write-Host ''; Write-Host '【3】ログインの状態を確かめます。' -ForegroundColor Cyan")
        p("& $exe " + " ".join(s["check"]))
        p("if ($LASTEXITCODE -ne 0) { Write-Host 'ログインがまだ終わっていないようです。' -ForegroundColor Yellow; Show-Help2; return }")
    p("Write-Host ''; Write-Host '終わりました。この画面は閉じてかまいません。見積アプリの「アカウント設定」で状態を確かめてください。' -ForegroundColor Green")
    return "\r\n".join(out) + "\r\n"


def open_window(key: str, act: str, exe: Optional[str]) -> dict:
    """サーバーPCの画面にターミナルを開く"""
    s = SPEC.get(key)
    if not s or act not in ACTS or (act == "logout" and not s.get("logout")):
        return {"ok": False, "message": "指定が正しくありません"}
    if not exe and (act != "setup" or not s["install"]):
        return {"ok": False, "message": f"{s['name']} が入っていません" + ("。「入れてログインする」を押してください" if s["install"] else "。初期設定で入れてください")}
    if sys.platform != "win32":
        return {"ok": False, "message": "Windows のサーバーPCでだけ開けます"}
    f = Path(tempfile.gettempdir()) / f"quote_ai_{key}_{act}.ps1"
    f.write_bytes(b"\xef\xbb\xbf" + script(key, act, exe).encode("utf-8"))       # BOM 付き(Windows PowerShell 5.1 で日本語が化けない)
    what = {"setup": "を入れてログイン", "login": " ログイン", "logout": " のキーを消す"}[act]
    title = s["name"] + what
    subprocess.Popen(f'start "{title}" powershell -NoProfile -ExecutionPolicy Bypass -NoExit -File "{f}"', shell=True)
    print(f"解析AI: 「{title}」のターミナルを開きました")
    return {"ok": True, "message": f"サーバーPCに「{title}」のターミナルを開きました。そちらの案内どおりに進めてください"}


def opencode_services(auth: Path) -> list:
    """OpenCode に登録してあるサービスの名前だけ(キーの値は返さない)"""
    try:
        d = json.loads(auth.read_text(encoding="utf-8"))
        return sorted(str(k) for k in d) if isinstance(d, dict) else []
    except (OSError, ValueError):
        return []
