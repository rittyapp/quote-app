"""GitHub からの更新(2026-12-19 ユーザー指示)

「GitHub が更新されたら通知が出て、クリックしたら簡単にアップデートできるように」
  - 30分ごとに git fetch して、GitHub に新しい版があるか調べる(GitHub から入れた環境 = 【6】DATA に .git がある時だけ)
  - 新しい版があれば 一覧の上の帯 と タスクトレイの通知 に出す(/api/update/status・/api/server/clients の "update")
  - 「更新する」で git pull → 部品(requirements.txt)が変わっていれば pip → 見積アプリを起動し直す
  - 開発しているPC(sekkei2。GitHub へ送る側)は GitHub より新しいので、通知は出ない
データ(【1】〜【5】・db・logs など)は GitHub に入れていないので、更新しても消えない。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .paths import DATA, BASE

INTERVAL_SEC = 30 * 60
_S: dict = {"enabled": None, "checked_at": None, "behind": 0, "ahead": 0, "commits": [], "error": None,
            "applying": False, "applied_at": None, "message": None, "remote": None, "branch": None, "head": None}
_LOCK = threading.Lock()
RESTART_CODE = 75          # 常駐アプリ(見積アプリ常駐.exe)は、この終了コードを「更新のための再起動」として扱う


def git_exe() -> str | None:
    for rt in (DATA / "runtime" / "git" / "cmd" / "git.exe", BASE / "runtime" / "git" / "cmd" / "git.exe"):   # 初期設定が入れた持ち運び版(2026-12-19)
        if rt.exists():
            return str(rt)
    g = shutil.which("git")
    if g:
        return g
    for p in (r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe")):
        if Path(p).exists():
            return p
    return None


def _git(*args, timeout=60) -> tuple[int, str]:
    g = git_exe()
    if not g:
        return 127, "git が見つかりません"
    kw = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x08000000            # CREATE_NO_WINDOW(ターミナルを出さない)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C.UTF-8")
    try:
        r = subprocess.run([g, "-C", str(DATA), *args], capture_output=True, timeout=timeout, env=env, **kw)
    except subprocess.TimeoutExpired:
        return 124, "git の応答がありません(ネットワークを確認してください)"
    out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
    if r.returncode != 0 and "safe.directory" in out and not _S.get("safe_fixed"):
        # NAS のフォルダで「持ち主が違う」と止まった時は、git が示すとおりにこのフォルダだけ許可して1回だけやり直す
        import re
        m = re.search(r"safe\.directory\s+'?([^'\r\n]+)'?", out)
        if m:
            _S["safe_fixed"] = True
            subprocess.run([g, "config", "--global", "--add", "safe.directory", m.group(1).strip()], capture_output=True, timeout=30, **kw)
            return _git(*args, timeout=timeout)
    return r.returncode, out.strip()


def enabled() -> bool:
    return (DATA / ".git").exists() and bool(git_exe())


def check() -> dict:
    """GitHub に新しい版があるか調べる(数秒)"""
    with _LOCK:
        if not enabled():
            _S.update({"enabled": False, "error": None,
                       "message": "配布元から入れた環境ではないので、更新の確認はしません" if not (DATA / ".git").exists() else "git が見つかりません(自動見積もりアプリサーバー初期設定.bat の 手順2 で Git を入れてください)"})
            return status()
        _S["enabled"] = True
        rc, out = _git("fetch", "--quiet", "origin", timeout=90)
        _S["checked_at"] = datetime.now().isoformat(timespec="seconds")
        if rc != 0:
            _S["error"] = ("配布元に接続できませんでした。ネットワークか 配布元のログイン(自動見積もりアプリサーバー初期設定.bat の 配布元ログイン用の部品)を確認してください: " + out[-200:])
            return status()
        _S["error"] = None
        _, br = _git("rev-parse", "--abbrev-ref", "HEAD")
        _, head = _git("rev-parse", "--short", "HEAD")
        rc1, b = _git("rev-list", "--count", "HEAD..@{u}")
        rc2, a = _git("rev-list", "--count", "@{u}..HEAD")
        _, log = _git("log", "--format=%h\t%cd\t%s", "--date=format-local:%m/%d %H:%M", "-n", "15", "HEAD..@{u}")
        _S.update({"branch": br, "head": head, "behind": int(b) if rc1 == 0 and b.isdigit() else 0,
                   "ahead": int(a) if rc2 == 0 and a.isdigit() and not (a != "0" and rewritten()) else 0,
                   "commits": [dict(zip(("id", "at", "title"), ln.split("\t", 2))) for ln in log.splitlines() if ln.count("\t") >= 2]})
        if rc1 != 0:
            _S["error"] = "配布元の追跡先(ブランチ)が決まっていません。自動見積もりアプリサーバー初期設定.bat をもう一度実行してください"
        return status()


def status() -> dict:
    return {k: _S[k] for k in ("enabled", "checked_at", "behind", "ahead", "commits", "error", "applying", "applied_at", "message", "branch", "head")} | {"auto_off": auto_off()}


def auto_off() -> bool:
    """自動更新をオフにしているか(db/update.json。サーバーごと。配布元には送らない)"""
    import json
    try:
        return bool(json.loads((DATA / "db" / "update.json").read_text(encoding="utf-8")).get("auto_off"))
    except (OSError, ValueError, AttributeError):
        return False


def set_auto(off: bool) -> dict:
    import json
    p = DATA / "db" / "update.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"auto_off": bool(off), "at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False), encoding="utf-8")
    _S.update(message=None, notified=None)
    print("自動更新をオフにしました(新しい版は「更新する」を押した時だけ入ります)" if off else "自動更新をオンにしました")
    return status()


def brief() -> dict:
    """常駐アプリ(トレイ)用の短い形"""
    return {"behind": _S["behind"], "head": _S["head"], "top": (_S["commits"][0]["title"] if _S["commits"] else ""), "applying": _S["applying"]}


def rewritten() -> bool:
    """配布元の履歴が作り直されて、手元とつながりが無い(2026-12-22: 古い履歴を消しても更新できるように)。
    手元で進んでいるだけ(開発しているPC)や、確かめられない時は False"""
    rc, out = _git("merge-base", "HEAD", "origin/main")
    return rc == 1 and not out.strip() and _git("rev-parse", "--verify", "-q", "origin/main")[0] == 0


def _changed(old: str, files: tuple) -> bool:
    rc, out = _git("diff", "--name-only", old, "HEAD")
    return rc == 0 and any(f in out.splitlines() for f in files)


def _pip_user() -> list:
    """持ち運び版の Python(runtime\\python)には直接入れる。それ以外(今までの PC)はユーザー領域に"""
    return [] if "runtime" in Path(sys.executable).parts else ["--user"]


def apply() -> dict:
    """git pull して起動し直す。起動し直しは返事を返した後(1.5秒後)"""
    with _LOCK:
        if _S["applying"]:
            return {"ok": False, "message": "今、更新しています"}
        if not enabled():
            return {"ok": False, "message": "配布元から入れた環境ではないので更新できません"}
        rc, dirty = _git("-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=no")
        changed = [ln.split(maxsplit=1)[-1].strip('"') for ln in (dirty.splitlines() if rc == 0 else []) if ln.strip()]
        # config/ の設定(モデルの選択・補正値・画面の設定など)はアプリ自身が書き換える → そのPCの値を残したまま更新する(2026-12-20)
        keep = {f: (DATA / f).read_bytes() for f in changed if (f.startswith("config/") or f.startswith("テックス自動入力/DATA/config/")) and (DATA / f).is_file()}
        prog = [f for f in changed if f not in keep]
        # GitHub の版と同じ中身に書き換わっているだけの物(開発用 PC で先に入れた等)は、書き換えではない(2026-12-20)
        same = [f for f in prog if (DATA / f).is_file() and (DATA / f).read_bytes() == _show("origin/main", f)]
        prog = [f for f in prog if f not in same]
        if prog:
            files = ", ".join(prog[:5])
            return {"ok": False, "fix": "人", "message": f"このPCでプログラムのファイルが書き換えられているので、自動では更新しません({files})。"
                    "書き換えたのが自分でなければ、自動見積もりアプリサーバー初期設定.bat を開き、任意の「プログラムを 配布元の版に戻す」を選んで実行してください"}
        _S["applying"] = True
        _, old = _git("rev-parse", "HEAD")
        old = old.strip()
    try:
        print("配布元から更新しています…")
        # 先に入れてある新しいファイル(まだ git が知らない物)が GitHub の版と同じ中身なら、pull がぶつからないように外しておく(pull で同じ物が入る。2026-12-22)
        _, unk = _git("-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=A", "HEAD", "origin/main")
        early = [f for f in unk.splitlines() if f.strip() and f not in changed and (DATA / f).is_file()]
        other = [f for f in early if (DATA / f).read_bytes() != _show("origin/main", f)]
        if other:
            _S["applying"] = False
            return {"ok": False, "fix": "人", "message": f"配布元の新しいファイルと同じ名前で中身の違うファイルがあるので、自動では更新しません({', '.join(other[:5])})。"
                    "そのファイルの名前を変えるか消してください"}
        back = {f: (DATA / f).read_bytes() for f in [*early, *same]}      # 更新できなかった時に戻す物
        for f in early:
            (DATA / f).unlink()
        if keep or same:
            _git("checkout", "--", *keep, *same)       # いったん元に戻して pull(same は pull で同じ中身になる)。keep はあとでこのPCの値を重ねる
        if rewritten():                                # 書き換えられたプログラムが無い事は上で確かめてある。設定(keep)はあとで重ねる
            rc, out = _git("reset", "--hard", "--quiet", "origin/main", timeout=180)
        else:
            rc, out = _git("pull", "--ff-only", "--quiet", timeout=180)
        if keep:
            _restore_settings(keep, old)
        if rc != 0:
            for f, data in back.items():
                (DATA / f).parent.mkdir(parents=True, exist_ok=True)
                (DATA / f).write_bytes(data)
            _S["applying"] = False
            return {"ok": False, "fix": "設定", "message": "更新できませんでした(ネットワークか 配布元のログインを確認してください): " + out[-300:]}
        if _changed(old, ("requirements.txt",)):
            print("部品(requirements.txt)が変わったので入れ直します…")
            subprocess.run([sys.executable, "-m", "pip", "install", *_pip_user(), "--disable-pip-version-check", "-q", "-r", str(DATA / "requirements.txt")],
                           timeout=900)
        _, head = _git("rev-parse", "--short", "HEAD")
        _S.update({"applied_at": datetime.now().isoformat(timespec="seconds"), "behind": 0, "commits": [], "head": head,
                   "message": f"更新しました({head})。見積アプリを起動し直します"})
        print(f"更新しました({head})。見積アプリを起動し直します")
        threading.Timer(1.5, restart).start()
        return {"ok": True, "message": _S["message"], "head": head}
    except Exception as ex:  # noqa: BLE001
        _S["applying"] = False
        return {"ok": False, "fix": "アプリ", "message": f"更新の途中で止まりました(アプリの修正が必要です): {type(ex).__name__}: {ex}"}


def _restore_settings(keep: dict, old: str) -> None:
    """このPCで書き換わっていた設定ファイルを戻す。GitHub 側でも変わっていれば 3者マージ(食い違う行はこのPCの値)"""
    import tempfile
    for f, mine in keep.items():
        dst = DATA / f
        try:
            rc, diff = _git("diff", "--name-only", old, "HEAD", "--", f)
            if rc != 0 or not diff.strip():
                dst.write_bytes(mine)                   # GitHub 側は変わっていない → このPCのままに戻す
                continue
            with tempfile.TemporaryDirectory() as td:
                a, b, c = Path(td, "mine"), Path(td, "base"), Path(td, "new")
                a.write_bytes(mine)
                b.write_bytes(_show(old, f))
                c.write_bytes(dst.read_bytes())
                g = git_exe()
                kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
                r = subprocess.run([g, "merge-file", "-p", str(a), str(b), str(c)], capture_output=True, timeout=30, **kw)
                if r.returncode == 0 and r.stdout:
                    dst.write_bytes(r.stdout)               # 食い違いなし
                    continue
                ov = _overlay(mine, b.read_bytes(), c.read_bytes())
                if ov is not None:
                    dst.write_bytes(ov)                     # GitHub の新しい版に、このPCで変えた「key: 値」の行だけ重ねる
                    continue
                r = subprocess.run([g, "merge-file", "-p", "--ours", str(a), str(b), str(c)], capture_output=True, timeout=30, **kw)
                dst.write_bytes(r.stdout if r.stdout else mine)
        except Exception as ex:  # noqa: BLE001
            dst.write_bytes(mine)                       # 失敗しても、このPCの設定は必ず残す
            print(f"設定 {f} の重ね合わせに失敗したので、このPCの値のままにしました: {ex}")


def _overlay(mine: bytes, base: bytes, new: bytes):
    """このPCで変わったのが一番外側の「key: 値」の行だけなら、新しい版のその行をこのPCの値にする。それ以外の変わり方は None"""
    import re
    rx = re.compile(r"^([A-Za-z_][\w\-]*):")
    def keyed(t):
        d, other = {}, []
        for ln in t.decode("utf-8", "replace").splitlines():
            m = rx.match(ln)
            (d.__setitem__(m.group(1), ln) if m else other.append(ln))
        return d, other
    km, om = keyed(mine)
    kb, ob = keyed(base)
    if om != ob:
        return None                                     # 字下げした中身(一覧など)まで変えている
    diff = {k: v for k, v in km.items() if kb.get(k) != v}
    lines = new.decode("utf-8", "replace").splitlines()
    for i, ln in enumerate(lines):
        m = rx.match(ln)
        if m and m.group(1) in diff:
            lines[i] = diff.pop(m.group(1))
    lines += list(diff.values())                        # 新しい版で消えていた key は末尾に足す
    return ("\n".join(lines) + "\n").encode("utf-8")


def _show(rev: str, f: str) -> bytes:
    g = git_exe()
    kw = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    r = subprocess.run([g, "-C", str(DATA), "show", f"{rev}:{f}"], capture_output=True, timeout=30, **kw)
    return r.stdout or b""


def restart() -> None:
    """見積アプリを起動し直す。常駐アプリ(exe)の下なら終了コード75で終わる → 常駐アプリが起動し直す"""
    if os.environ.get("QUOTE_TRAY") == "1":
        os._exit(RESTART_CODE)
    if "--tray" in sys.argv:                          # 見積アプリ常駐.bat(タスクトレイ)の時は、トレイの「再起動」と同じやり方
        from . import tray
        tray.relaunch()                               # うまくいけばここで終わる
        _S["applying"] = False
        return
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000200 | (0x00000010 if "--tray" not in sys.argv else 0x08000000)   # 新しいプロセスグループ + 新しい窓(常駐は窓なし)
    launcher = "import time,subprocess,sys;time.sleep(3);subprocess.Popen(sys.argv[2:],cwd=sys.argv[1],creationflags=%d)" % flags
    from .tray import NO_OPEN
    subprocess.Popen([sys.executable, "-c", launcher, str(DATA), sys.executable, *sys.argv], cwd=str(DATA), env={**os.environ, NO_OPEN: "1"},
                     creationflags=(0x00000008 if sys.platform == "win32" else 0))   # DETACHED_PROCESS
    os._exit(0)


def loop(busy=None) -> None:
    """起動1分後に1回、その後30分ごとに GitHub を確かめる。新しい版があれば、データが壊れないタイミング
    (解析AIが止まっている・書き込み中でない・数分だれも操作していない)を待って、自動で更新して起動し直す(2026-12-19 ユーザー指示)。
    busy() は「今は更新しない理由」(文字)か None を返す(app.py が渡す)"""
    time.sleep(60)
    while True:
        wait = INTERVAL_SEC
        try:
            if (DATA / ".git").exists():
                s = check()
                if s.get("behind") and auto_off():
                    _S["message"] = "自動更新はオフです。入れる時は「更新する」を押してください"
                    wait = 5 * 60                       # オンに戻した時に、早めに気づく
                elif s.get("behind"):
                    why = None
                    try:
                        why = busy() if busy else None
                    except Exception as ex:  # noqa: BLE001
                        why = f"状態を確かめられません({ex})"
                    key = f"{s['behind']}:{(s['commits'] or [{}])[0].get('id')}"
                    if key == _S.get("blocked"):
                        # 前に「このPCで書き換えられている」で止めた版のまま(2026-12-21: 30分ごとに NAS 全体を調べ直して重くしていた)。
                        # GitHub に次の版が来るまで調べ直さない
                        why = "skip"
                    if why == "skip":
                        pass
                    elif why:
                        _S["message"] = f"新しい版があります({s['behind']}件)。{why}ので、終わってから自動で更新します"
                        if key != _S.get("notified"):
                            _S["notified"] = key
                            print(_S["message"])
                        wait = 120                      # 2分ごとに、更新してよいか見直す
                    else:
                        print(f"配布元に新しい版があります({s['behind']}件)。今は作業中の物が無いので、自動で更新して起動し直します")
                        try:
                            from . import tray
                            tray.notify("見積アプリを自動で更新します", f"{s['behind']}件: {(s['commits'] or [{}])[0].get('title', '')}。数十秒で起動し直します")
                        except Exception:  # noqa: BLE001
                            pass
                        r = apply()
                        if not r.get("ok"):
                            print(r.get("message") or "自動の更新ができませんでした")
                            if r.get("fix") == "人":
                                _S["blocked"] = key          # 同じ版では、もう試さない(人が直すか、次の版が来るまで)
                            wait = 30 * 60
        except Exception as ex:  # noqa: BLE001
            _S["error"] = f"更新の確認で想定外のエラー(アプリの修正が必要です): {ex}"
            print(_S["error"])
        time.sleep(wait)
