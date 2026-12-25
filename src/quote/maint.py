"""常駐モニターをほかの PC から開く(2026-12-23 ユーザー指示)

標準は開いている: 見積アプリにつなぐ事を許可された PC(接続のパスワード・チェック)なら、常駐モニターも開ける。
サーバーPCで「保守用の鍵」を決めると閉じる: 鍵を入れた PC だけが開ける。サーバーPC自身はいつでも開ける。
一度開いた PC は、標準では時間の制限なし(「閉じる」・鍵の変更・許可の取り消し・IP の変更まで)。「8時間で閉じる」に印を付けたサーバーは8時間まで(2026-12-25 ユーザー指示)。

接続のパスワードも保守用の鍵も決めていないサーバーは、見積サーバーが動いているほかの PC からだけ、許可なしで常駐モニターに入れる
(2026-12-23 ユーザー指示。導入したばかりの PC を、その PC に触らずに設定するため)。見積アプリの画面・図面・見積には入れない。

鍵の守り方(サーバーごとに別の鍵。プログラムにも配布元にも共通の鍵は無い):
  - db/access_control.json の "maint" に PBKDF2 のハッシュだけ。混ぜる鍵(pepper)はサーバーPCの資格情報マネージャー(接続パスワードと同じ仕組み)
  - 設定・変更・削除はサーバーPCの画面からだけ。間違い10回で1分・全体で30回なら1分止める(長い鍵なので、打ち間違いで締め出さない。2026-12-25)。入れた文字はどこにも残さない
  - 鍵が読めない時(サーバーPCを替えた等)は開かずに閉じたまま
秘密の入力(保守用の鍵・接続パスワード・白銅/シンクスのアカウント)をほかの PC から送る時:
  - 通信は http なので、NaCl box(X25519 + XSalsa20-Poly1305)で包む。サーバーの鍵は起動ごとに作る(メモリだけ)
  - 1回だけ使える番号(nonce)を中に入れる。盗み見た物をもう一度送っても通らない
  - 盗み見は防げるが、通信を書き換える攻撃(偽サーバー)までは防げない。社内LANで使う前提
"""
from __future__ import annotations

import base64
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta
from typing import Optional

from . import access_control as ac

SESSION_HOURS = 8
LOCK_FAILS, LOCK_SEC = 10, 60          # 鍵は12文字以上なので、総当たりを遅らせるだけで足りる
_ip_fail: dict = {}
_ip_lock: dict = {}
_all_fail: list = []
_all_lock = [0.0]
_nonces: dict = {}                    # 1回だけ使える番号 -> (端末, 期限)
_sk = None


# ───────── 鍵 ─────────
def key_set() -> bool:
    with ac._LOCK:
        return bool((ac._load().get("maint") or {}).get("hash"))


def state() -> dict:
    with ac._LOCK:
        m = dict(ac._load().get("maint") or {})
    if not m.get("hash"):
        return {"set": False}
    return {"set": True, "limit": bool(m.get("limit")), "hours": SESSION_HOURS, "usable": not m.get("pepper") or ac._pepper(False) is not None,
            "changed_at": m.get("changed_at"), "changed_by": m.get("changed_by")}


def set_key(new, confirm, by: str) -> dict:
    new, confirm = str(new or ""), str(confirm or "")
    if new != confirm:
        return {"ok": False, "error": "2回の入力が違います。同じ鍵を2回入れてください"}
    if not 12 <= len(new) <= ac.MAX_LEN:
        return {"ok": False, "error": f"12文字以上・{ac.MAX_LEN}文字までにしてください"}
    if new != new.strip() or len(set(new)) < 5:
        return {"ok": False, "error": "前後の空白や、同じ文字ばかりの物は使えません(5種類以上の文字)"}
    if new.isdigit():
        return {"ok": False, "error": "数字だけの物(電話番号など)は使えません。文字を混ぜてください"}
    try:
        pepper = ac._pepper(True)
    except OSError as ex:
        return {"ok": False, "error": str(ex)}
    salt = os.urandom(16)
    h = ac._derive(new, salt, ac.ITER, pepper)
    with ac._LOCK:
        d = ac._load()
        had, limit = bool((d.get("maint") or {}).get("hash")), bool((d.get("maint") or {}).get("limit"))
        d["maint"] = {"iter": ac.ITER, "salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(h).decode(),
                      "pepper": bool(pepper), "changed_at": ac._now(), "changed_by": by, "limit": limit, "sessions": {}}
        ac._hist("保守用の鍵を変更" if had else "保守用の鍵を設定(ほかの PC は鍵を入れないと常駐モニターを開けない)", by)
        ac._save()
    print(f"保守用の鍵を{'変更' if had else '設定'}しました ← {by}")
    return {"ok": True, "maint": state()}


def clear_key(by: str) -> dict:
    with ac._LOCK:
        d = ac._load()
        if d.pop("maint", None):
            ac._hist("保守用の鍵を消した(つなぐ事を許可した PC なら常駐モニターを開ける)", by)
            ac._save()
            print(f"保守用の鍵を消しました ← {by}")
    return {"ok": True, "maint": state()}


def _live(m: dict, s: Optional[dict]) -> bool:
    """この PC の「開いた印」がまだ使えるか。前の版の印(at が無い物)は、その時に決めた期限まで"""
    if not s:
        return False
    if not s.get("at"):
        return s.get("until", "") > ac._now()
    return not m.get("limit") or s["at"] > (datetime.now() - timedelta(hours=SESSION_HOURS)).isoformat(timespec="seconds")


def set_limit(on: bool, by: str) -> dict:
    """8時間で閉じる / 制限なし。切れた印はここで消す(制限なしに戻しても生き返らない)"""
    with ac._LOCK:
        m = ac._load().get("maint") or {}
        if not m.get("hash"):
            return {"ok": False, "error": "先に保守用の鍵を決めてください"}
        if bool(m.get("limit")) != bool(on):
            m["sessions"] = {k: s for k, s in (m.get("sessions") or {}).items() if _live(m, s)}
            m["limit"] = bool(on)
            m["sessions"] = {k: s for k, s in m["sessions"].items() if _live(m, s)}
            t = f"常駐モニターを開ける時間を {f'{SESSION_HOURS}時間まで' if on else '制限なし'} にした"
            ac._hist(t, by)
            ac._save()
            print(f"{t} ← {by}")
    return {"ok": True, "maint": state()}


# ───────── 開けるか ─────────
def may_open(tok: Optional[str], ip: str) -> bool:
    """サーバーPC以外の PC が常駐モニターを開けるか。つなぐ許可が無い PC は開けない"""
    if not tok or not ac.is_allowed(tok):
        return False
    with ac._LOCK:
        m = ac._load().get("maint") or {}
        if not m.get("hash"):
            return True
        s = (m.get("sessions") or {}).get(ac.dev_id(tok))
        return bool(s and s.get("ip") == ip and _live(m, s))


def bare() -> bool:
    """接続のパスワードも保守用の鍵も決めていない(導入したばかりの)サーバーか"""
    with ac._LOCK:
        d = ac._load()
        return not d.get("password") and not (d.get("maint") or {}).get("hash")


# 許可の無いサーバーPC に見せる物 = 常駐モニターとその中の画面が使う物だけ(図面・見積・仕入れは入れない)
_MONITOR_PATHS = {"/monitor", "/monitor.html", "/accounts", "/accounts.html", "/progress", "/nacl.js", "/api/servers/lan", "/api/progress"}
_MONITOR_HEADS = ("/api/server/", "/api/maint/", "/api/update/", "/api/ai/", "/api/accounts/", "/api/agent/", "/api/auth/")
_ACCOUNT_PATHS = {"/api/hakudo/status", "/api/hakudo/deliveries", "/api/hakudo/account", "/api/hakudo/account/delete",
                  "/api/shinx/status", "/api/shinx/account", "/api/shinx/account/delete"}


def monitor_path(p: str) -> bool:
    return p in _MONITOR_PATHS or p in _ACCOUNT_PATHS or p.startswith(_MONITOR_HEADS)


def unlock(tok: str, ip: str, key, by: str) -> dict:
    key, now = str(key or ""), time.time()
    if not ac.is_allowed(tok):
        return {"ok": False, "error": "この PC は接続を許可されていません"}
    with ac._LOCK:
        m = dict(ac._load().get("maint") or {})
        left = int(max(_ip_lock.get(ip, 0) - now, _all_lock[0] - now, 0))
    if not m.get("hash"):
        return {"ok": True}
    if left:
        return {"ok": False, "error": f"間違いが続いたので、しばらく入力を止めています(あと {left} 秒)", "locked": left}
    pepper = ac._pepper(False) if m.get("pepper") else None
    if m.get("pepper") and pepper is None:
        return {"ok": False, "error": "サーバーPCの常駐モニターで、保守用の鍵を設定し直す必要があります"}
    ok = bool(key) and len(key) <= ac.MAX_LEN and hmac.compare_digest(
        ac._derive(key, base64.b64decode(m["salt"]), int(m["iter"]), pepper), base64.b64decode(m["hash"]))
    with ac._LOCK:
        cur = ac._load().get("maint") or {}
        if ok and cur.get("hash") == m["hash"]:
            ss = {k: v for k, v in (cur.get("sessions") or {}).items() if _live(cur, v)}
            ss[ac.dev_id(tok)] = {"ip": ip, "at": ac._now()}
            cur["sessions"] = ss
            _ip_fail.pop(ip, None)
            ac._hist("保守用の鍵で常駐モニターを開いた", by)
            ac._save()
            print(f"保守用の鍵で常駐モニターを開きました ← {by}")
            return {"ok": True}
        f = _ip_fail[ip] = [t for t in _ip_fail.get(ip, []) if now - t < ac.IP_LOCK_WINDOW] + [now]
        _all_fail[:] = [t for t in _all_fail if now - t < ac.ALL_LOCK_WINDOW] + [now]
        msg = "鍵が違います"
        if len(f) >= LOCK_FAILS:
            _ip_lock[ip], _ip_fail[ip] = now + LOCK_SEC, []
            msg += f"。{LOCK_FAILS}回続いたので {LOCK_SEC // 60} 分だけ入力を止めます"
            ac._hist(f"保守用の鍵の間違いが{LOCK_FAILS}回続いたので{LOCK_SEC // 60}分止めた", by)
            ac._save()
        else:
            msg += f"(あと {LOCK_FAILS - len(f)} 回間違えると {LOCK_SEC // 60} 分止まります)"
        if len(_all_fail) >= ac.ALL_LOCK_FAILS:
            _all_lock[0] = now + LOCK_SEC
            _all_fail.clear()
    time.sleep(0.5)
    return {"ok": False, "error": msg}


def leave(tok: Optional[str], by: str) -> dict:
    with ac._LOCK:
        ss = (ac._load().get("maint") or {}).get("sessions") or {}
        if tok and ss.pop(ac.dev_id(tok), None):
            ac._hist("常駐モニターを閉じた(鍵をもう一度入れるまで開けない)", by)
            ac._save()
    return {"ok": True}


# ───────── 秘密の入力を包む ─────────
def _secret():
    global _sk
    if _sk is None:
        from nacl.public import PrivateKey
        _sk = PrivateKey.generate()
    return _sk


def offer(tok: str) -> dict:
    """画面に渡す物: サーバーの公開鍵と、1回だけ使える番号"""
    try:
        pk = bytes(_secret().public_key)
    except ImportError:
        return {"error": "ほかの PC からの秘密の入力に使う部品(pynacl)が、サーバーPCに入っていません。"
                         "サーバーPCで初期設定を開き「部品」を入れるか、サーバーPCの画面から入力してください"}
    n, now = secrets.token_urlsafe(24), time.time()
    with ac._LOCK:
        for k in [k for k, v in _nonces.items() if v[1] < now]:
            _nonces.pop(k, None)
        while len(_nonces) >= 500:
            _nonces.pop(next(iter(_nonces)))
        _nonces[n] = (ac.dev_id(tok), now + 300)
    return {"pk": base64.b64encode(pk).decode(), "n": n}


def unseal(tok: str, path: str, b) -> dict:
    """包んだ中身を開ける。宛先(path)・端末・番号が合わない物は受け取らない"""
    s = b.get("sealed") if isinstance(b, dict) else None
    if not isinstance(s, dict):
        raise ValueError("ほかの PC からの秘密の入力は、暗号化した物だけ受け取ります。画面を開き直してください")
    try:
        from nacl.public import Box, PublicKey
        raw = Box(_secret(), PublicKey(base64.b64decode(s["pk"]))).decrypt(base64.b64decode(s["box"]), base64.b64decode(s["nonce"]))
        d = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001  中身や鍵をログに出さない
        raise ValueError("暗号化した入力を読めませんでした。画面を開き直して、もう一度入れてください") from None
    with ac._LOCK:
        v = _nonces.pop(str(d.get("n") or ""), None)
    if not v or v[1] < time.time() or v[0] != ac.dev_id(tok) or d.get("path") != path or not isinstance(d.get("body"), dict):
        raise ValueError("入力の期限が切れました。もう一度押してください")
    return d["body"]
