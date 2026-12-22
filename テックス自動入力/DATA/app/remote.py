"""見積アプリ(サーバー)から入力データを受け取る仕組み(2026-10-29 ユーザー指示)

見積アプリが動いていないPCでも、ブラウザで「自動入力」を押せば、そのPCのテックスに入力できるようにする。

  1) ブラウザ: 見積アプリにジョブを作ってもらい、 techsinput://run?server=<見積アプリのURL>&job=<番号> を開く
  2) Windows: techsinput:// に登録された TechsInput.exe を起動する(このPCで1回だけ登録。管理者権限は要らない)
  3) exe: 見積アプリから入力データ(JSON)を受け取り、このPCの一時フォルダに置いて入力する
  4) exe: 結果を見積アプリに返す。全行入った時だけ、見積アプリが「テックス入力済み」にする

登録は HKEY_CURRENT_USER\\Software\\Classes\\techsinput だけ(そのユーザーだけ・元に戻せる)。
exe を普通に起動した時にも毎回登録し直す(exe の場所が変わってもついていく)。
"""
import json
import logging
import os
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("remote")
SCHEME = "techsinput"
REG_VERSION = 1           # 登録の作りを変えた時に上げる(見積アプリが「自動入力を更新」ボタンにする)


def _opener():
    # 社内LANの見積アプリへ直接つなぐ(Windowsのプロキシ設定を通さない)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def register(exe=None):
    """techsinput:// をこの exe に結び付ける(このユーザーだけ)。戻り値: 登録したコマンド or None"""
    if sys.platform != "win32":
        return None
    exe = exe or (sys.executable if getattr(sys, "frozen", False) else None)
    if not exe:
        return None              # Python で動かしている時は登録しない(exe だけ)
    import winreg
    cmd = f'"{exe}" --url "%1"'
    base = rf"Software\Classes\{SCHEME}"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:テックス自動入力")
            winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\DefaultIcon") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, f'"{exe}",0')
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\shell\open\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, cmd)
        return cmd
    except OSError as e:
        log.warning("techsinput:// を登録できませんでした: %s", e)
        return None


def registered_command():
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{SCHEME}\shell\open\command") as k:
            return winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None


def parse_url(url):
    """techsinput://run?server=...&job=... → (server, job)"""
    u = urllib.parse.urlparse(url.strip().strip('"'))
    q = dict(urllib.parse.parse_qsl(u.query))
    server, job = q.get("server", "").rstrip("/"), q.get("job", "")
    if not server.startswith(("http://", "https://")) or not job:
        raise ValueError(f"呼び出しの形が違います: {url}")
    return server, job


def fetch_job(server, job):
    """見積アプリから入力データを受け取り、このPCの一時フォルダに JSON として置く。→ (ファイル一覧, ジョブ情報)"""
    import socket
    url = (f"{server}/api/techs/job?job={urllib.parse.quote(job)}&pc={urllib.parse.quote(socket.gethostname())}"
           f"&rv={REG_VERSION}")
    with _opener().open(url, timeout=20) as r:
        d = json.loads(r.read().decode("utf-8"))
    if d.get("error"):
        raise ValueError(d["error"])
    work = Path(tempfile.gettempdir()) / "TechsInput" / job
    work.mkdir(parents=True, exist_ok=True)
    files = []
    for f in d.get("files") or []:
        p = work / Path(f["name"]).name
        p.write_text(json.dumps(f["body"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        files.append(p)
    log.info("見積アプリからジョブ %s を受け取りました: %s 行 / %s ファイル", job, d.get("rows"), len(files))
    return files, d


def report(server, job, result):
    """結果を見積アプリに返す(失敗しても入力自体には影響させない)"""
    try:
        body = json.dumps({"job": job, **result}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{server}/api/techs/job_result", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with _opener().open(req, timeout=20) as r:
            r.read()
        log.info("結果を見積アプリに返しました: %s", result.get("code"))
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("結果を見積アプリに返せませんでした: %s", e)
        return False


def hello(server):
    """登録した事を見積アプリに知らせる(見積アプリの「自動入力」ボタンに「このPCで使えます」のランプが付く)"""
    import socket
    if not server or not str(server).startswith(("http://", "https://")):
        return False
    try:
        body = json.dumps({"pc": socket.gethostname(), "reg_version": REG_VERSION, "exe": sys.executable}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(f"{str(server).rstrip('/')}/api/techs/hello", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with _opener().open(req, timeout=10) as r:
            r.read()
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("見積アプリに登録を知らせられませんでした: %s", e)
        return False
