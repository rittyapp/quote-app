"""接続の許可(2026-12-21 ユーザー指示)

ほかの PC(クライアント)から見積アプリにつなぐ時は、
  - サーバーPC(常駐モニター →「接続の許可」または「接続PC」)でチェックを入れた PC、または
  - 正しいパスワードを入れた PC
だけがつなげる。サーバーPC自身はいつでもつなげる。

PC の見分け方: ブラウザに長い乱数(クッキー aq_dev。HttpOnly)を持たせ、サーバーにはそのハッシュ(SHA-256)だけを残す。
  IP アドレスは DHCP で変わるので、IP だけでは許可しない(テックス自動入力の exe だけは、許可済みの PC と同じ IP なら通す)。

パスワードの守り方:
  - 平文では保存しない。PBKDF2-HMAC-SHA256(60万回・PC ごとのランダムな salt)のハッシュだけを db/access_control.json に置く
  - さらに「鍵(pepper)」を混ぜる。鍵は サーバーPCの Windows 資格情報マネージャーにだけ置く(ファイルや NAS には無い)。
    → access_control.json が NAS ごと持ち出されても、鍵が無いので総当たりできない
    → サーバーPCを替えた時は鍵が無いので、新しいサーバーPCでパスワードを設定し直す(常駐モニターに出る)
  - 比べる時は hmac.compare_digest(時間で推測されない)。画面にもAPIにもパスワードやハッシュは出さない
  - 入力は2回(両方同じで8文字以上)。設定・変更・削除・許可・取り消しは日時と PC を履歴に残し、常駐モニターに出す
  - 間違いが続いたら止める(同じ PC で5回 → 15分、全体で30回/10分 → 10分)
間違えた入力(ユーザー指示 2026-12-21「間違えた回数と最終入力文字列を表示」):
  回数・最後の日時はファイルに残す。入れた文字は本物の打ち間違いのことがあるので ファイルには書かず、
  見積アプリが動いている間のメモリにだけ置き、サーバーPCの常駐モニターにだけ出す(再起動で消える)。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from typing import Optional

from .paths import DATA

FILE = DATA / "db" / "access_control.json"
COOKIE = "aq_dev"
ITER = 600_000
MIN_LEN = 8
MAX_LEN = 128
PEPPER_CRED = "自動見積もり-接続パスワードの鍵"
IP_LOCK_FAILS, IP_LOCK_WINDOW, IP_LOCK_SEC = 5, 30 * 60, 15 * 60
ALL_LOCK_FAILS, ALL_LOCK_WINDOW, ALL_LOCK_SEC = 30, 10 * 60, 10 * 60
KEEP_PENDING_DAYS = 60
MAX_DEVICES = 300
MAX_HISTORY = 300

_LOCK = threading.RLock()
_HASH_GATE = threading.Semaphore(2)          # PBKDF2 は重いので同時に2つまで(大量の入力でサーバーが止まらないように)
_data: Optional[dict] = None
_saved_at = 0.0
_dirty = False
_ip_fail: dict = {}                           # ip -> [失敗の時刻...]
_ip_lock: dict = {}                           # ip -> 止める期限
_all_fail: list = []
_all_lock = [0.0]
_last_wrong: dict = {}                        # 端末ID -> 最後に入れた間違いの文字(メモリだけ。ファイルには書かない)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ───────── 保存 ─────────
def _load() -> dict:
    global _data
    if _data is None:
        d = {}
        try:
            d = json.loads(FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except Exception as ex:  # noqa: BLE001
            print(f"接続の許可の設定ファイルが読めません。許可はサーバーPCだけになります(ファイルを確認: {FILE}): {ex}")
        d.setdefault("password", None)
        d.setdefault("devices", {})
        d.setdefault("ips", {})
        d.setdefault("history", [])
        _data = d
    return _data


def _save(force: bool = True) -> None:
    """force=False は「最後に見た時刻」だけの更新(1分に1回まとめて書く)"""
    global _saved_at, _dirty
    _dirty = True
    if not force and time.time() - _saved_at < 60:
        return
    d = _load()
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, FILE)
        _saved_at, _dirty = time.time(), False
    except OSError as ex:
        print(f"接続の許可を保存できませんでした(db フォルダの書き込みを確認): {ex}")


def flush() -> None:
    with _LOCK:
        if _dirty:
            _save()


def _hist(what: str, by: str, detail: str = "") -> None:
    h = _load()["history"]
    h.insert(0, {"at": _now(), "what": what, "by": by, **({"detail": detail} if detail else {})})
    del h[MAX_HISTORY:]


# ───────── 端末(ブラウザ)の見分け ─────────
def token_from(cookie_header: Optional[str]) -> Optional[str]:
    if not cookie_header:
        return None
    try:
        c = SimpleCookie()
        c.load(cookie_header)
        v = c.get(COOKIE)
        t = v.value if v else None
        return t if t and 30 <= len(t) <= 100 else None
    except Exception:  # noqa: BLE001
        return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def cookie_header(tok: str) -> str:
    return f"{COOKIE}={tok}; Path=/; Max-Age=315360000; HttpOnly; SameSite=Lax"


def dev_id(tok: str) -> str:
    return hashlib.sha256(("aq-dev:" + tok).encode("utf-8")).hexdigest()


def is_allowed(tok: Optional[str]) -> bool:
    if not tok:
        return False
    with _LOCK:
        r = _load()["devices"].get(dev_id(tok))
        return bool(r and r.get("allowed"))


def seen(tok: str, ip: str, name: str, page: bool) -> None:
    """つないできた端末を記録する。許可されていない端末は、画面(HTML)を開いた時・パスワードを入れた時だけ新しく記録する"""
    i = dev_id(tok)
    with _LOCK:
        d = _load()
        devs = d["devices"]
        r = devs.get(i)
        if r is None:
            if not page and ip not in d["ips"]:
                return
            r = devs[i] = {"name": name, "ip": ip, "first": _now(), "last": _now(), "allowed": False, "tries": 0}
            pre = d["ips"].pop(ip, None)                # 接続PC(IP)の行で先にチェックしてあった
            if pre and pre.get("until", "") >= _now():
                r.update(allowed=True, how=pre.get("how") or "接続PCの一覧で許可", allowed_at=_now(), allowed_by=pre.get("by", ""))
                _hist(f"PCを許可({pre.get('how') or '接続PCの一覧で先にチェック'})", pre.get("by", ""), f"{name}({ip})")
            _prune(devs)
            _save()
            return
        changed = r.get("ip") != ip or r.get("name") != name
        r.update(ip=ip, name=name, last=_now())
        _save(force=changed)


def _prune(devs: dict) -> None:
    old = (datetime.now() - timedelta(days=KEEP_PENDING_DAYS)).isoformat(timespec="seconds")
    for k in [k for k, r in devs.items() if not r.get("allowed") and r.get("last", "") < old]:
        devs.pop(k, None)
    if len(devs) > MAX_DEVICES:                         # 許可していない古い物から消す
        for k, _ in sorted(((k, r) for k, r in devs.items() if not r.get("allowed")), key=lambda x: x[1].get("last", ""))[:len(devs) - MAX_DEVICES]:
            devs.pop(k, None)


def migrate_from_history(self_ips=()) -> int:
    """初めて「接続の許可」を使う時(db/access_control.json が無い時)だけ: これまでつないでいた PC を全部 許可にしておく
    (2026-12-21 ユーザー指示「sekkei2 に接続していたリストは全て許可しておいて欲しい」)。その IP から次に来たブラウザを許可する"""
    with _LOCK:
        if FILE.exists():
            return 0
        d = _load()
        try:
            from . import access_log
            rows = access_log.known()
        except Exception as ex:  # noqa: BLE001
            print(f"これまでの接続PCを許可にできませんでした(接続PCの一覧を確認): {ex}")
            rows = []
        n = 0
        for r in rows:
            ip, pc = str(r.get("ip") or ""), str(r.get("pc") or "")
            if not ip or ip in ("127.0.0.1", "::1") or ip in set(self_ips) or pc.endswith("(このPC)") or ip in d["ips"]:
                continue
            d["ips"][ip] = {"at": _now(), "by": "移行(これまでつないでいたPC)", "how": "これまでつないでいたPC", "pc": pc,
                            "until": "9999-12-31T00:00:00"}
            n += 1
        if n:
            _hist(f"これまでつないでいた PC {n}台を許可にした(次につないだ時にパスワードなしで通る)", "移行",
                  "、".join(v.get("pc") or k for k, v in d["ips"].items())[:200])
        _save()
        return n


def is_open() -> bool:
    """パスワードなしでどの PC もつなげる状態か。初期設定は つなげない(2026-12-22 ユーザー指示「パスワードを入れないと他から接続できないのを初期設定に」)。
    常駐モニターで「パスワードなしの接続を許す」を付けていて、パスワードが未設定の時だけ True"""
    with _LOCK:
        d = _load()
        return not d["password"] and d.get("open_no_password") is True


def set_open(on: bool, by: str) -> dict:
    with _LOCK:
        d = _load()
        if bool(d.get("open_no_password")) != bool(on):
            d["open_no_password"] = bool(on)
            _hist("パスワードなしの接続を許す にした" if on else "パスワードなしの接続を許さない にした", by)
            _save()
            print(f"接続の許可: パスワードなしの接続を{'許す' if on else '許さない'} にしました ← {by}")
    return {"ok": True}


def auto_allow(tok: str, ip: str, name: str) -> bool:
    """未設定の間につないだ PC は 許可にしておく(あとでパスワードを決めても、そのまま使える)。
    サーバーPCで取り消した PC は自動では戻さない(未設定の間はつなげるが、許可の一覧ではチェック無し) → False"""
    i = dev_id(tok)
    with _LOCK:
        d = _load()
        r = d["devices"].get(i)
        if r is None:
            r = d["devices"][i] = {"name": name, "ip": ip, "first": _now(), "last": _now(), "allowed": True, "tries": 0,
                                   "how": "パスワード未設定の間につないだ", "allowed_at": _now(), "allowed_by": "自動"}
            d["ips"].pop(ip, None)
            _prune(d["devices"])
            _save()
            return True
        if not r.get("allowed") and not r.get("revoked_at"):
            r.update(allowed=True, how="パスワード未設定の間につないだ", allowed_at=_now(), allowed_by="自動")
            _save()
        changed = r.get("ip") != ip or r.get("name") != name
        r.update(ip=ip, name=name, last=_now())
        _save(force=changed)
        return bool(r.get("allowed"))


def allowed_ip(ip: str) -> bool:
    """テックス自動入力の exe 用: 30日以内に、許可済みのブラウザがこの IP から来ているか"""
    since = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    with _LOCK:
        return any(r.get("allowed") and r.get("ip") == ip and r.get("last", "") >= since for r in _load()["devices"].values())


# ───────── パスワード ─────────
def _pepper(create: bool) -> Optional[bytes]:
    """鍵はサーバーPCの資格情報マネージャーだけに置く。Windows 以外(テスト)は None"""
    if sys.platform != "win32":
        return None
    from . import hakudo_web as hw
    r = hw._cred_read(PEPPER_CRED)
    if r and r[1]:
        try:
            return base64.b64decode(r[1])
        except Exception:  # noqa: BLE001
            return None
    if not create:
        return None
    key = os.urandom(32)
    ctypes, wintypes, adv, P = hw._adv()
    blob = base64.b64encode(key).decode("ascii").encode("utf-16-le")
    buf = ctypes.create_string_buffer(blob, len(blob))
    c = P._type_()
    c.Type, c.TargetName, c.UserName = 1, PEPPER_CRED, "quote-app"
    c.Comment = "自動見積もり作成: 接続パスワードのハッシュに混ぜる鍵(消すとパスワードの設定し直しが要る)"
    c.CredentialBlobSize, c.CredentialBlob, c.Persist = len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)), 2
    if not adv.CredWriteW(ctypes.byref(c), 0):
        raise OSError(f"資格情報マネージャーに鍵を保存できませんでした(エラー {ctypes.get_last_error()})")
    return key


def _derive(pw: str, salt: bytes, it: int, pepper: Optional[bytes]) -> bytes:
    m = pw.encode("utf-8")
    if pepper:
        m = hmac.new(pepper, m, hashlib.sha256).digest()
    with _HASH_GATE:
        return hashlib.pbkdf2_hmac("sha256", m, salt, it)


def password_state() -> dict:
    with _LOCK:
        p = _load()["password"]
    if not p:
        return {"set": False}
    usable = not p.get("pepper") or _pepper(False) is not None
    return {"set": True, "usable": usable, "changed_at": p.get("changed_at"), "changed_by": p.get("changed_by"),
            "how": p.get("how"), "algo": f"PBKDF2-HMAC-SHA256 {p.get('iter', ITER):,}回" + (" + サーバーPCの鍵" if p.get("pepper") else "")}


def set_password(new: str, confirm: str, by: str) -> dict:
    new, confirm = str(new or ""), str(confirm or "")
    if new != confirm:
        return {"ok": False, "error": "2回の入力が違います。同じパスワードを2回入れてください"}
    if len(new) < MIN_LEN:
        return {"ok": False, "error": f"{MIN_LEN}文字以上にしてください"}
    if len(new) > MAX_LEN:
        return {"ok": False, "error": f"{MAX_LEN}文字までにしてください"}
    if new != new.strip():
        return {"ok": False, "error": "前後に空白を入れないでください"}
    if len(set(new)) < 3:
        return {"ok": False, "error": "同じ文字の繰り返しは使えません(3種類以上の文字を使ってください)"}
    try:
        pepper = _pepper(True)
    except OSError as ex:
        return {"ok": False, "error": str(ex)}
    salt = os.urandom(16)
    h = _derive(new, salt, ITER, pepper)
    with _LOCK:
        d = _load()
        had = bool(d["password"])
        d["password"] = {"algo": "pbkdf2_sha256", "iter": ITER, "salt": base64.b64encode(salt).decode(),
                         "hash": base64.b64encode(h).decode(), "pepper": bool(pepper),
                         "changed_at": _now(), "changed_by": by, "how": "変更" if had else "設定"}
        _hist("パスワードを変更" if had else "パスワードを設定", by)
        _save()
    print(f"接続のパスワードを{'変更' if had else '設定'}しました ← {by}")
    return {"ok": True, "password": password_state()}


def clear_password(by: str) -> dict:
    with _LOCK:
        d = _load()
        if not d["password"]:
            return {"ok": True}
        d["password"] = None
        _hist("パスワードを消した(これからはチェックした PC だけ)", by)
        _save()
    print(f"接続のパスワードを消しました ← {by}")
    return {"ok": True, "password": password_state()}


def _locked(ip: str) -> int:
    now = time.time()
    return int(max(_ip_lock.get(ip, 0) - now, _all_lock[0] - now, 0))


def login(tok: str, ip: str, name: str, pw: str, by: str) -> dict:
    """クライアントがパスワードを入れた。合っていればこの端末を許可する"""
    pw = str(pw or "")
    with _LOCK:
        p = _load()["password"]
        left = _locked(ip)
    if not p:
        return {"ok": False, "error": "パスワードがまだ設定されていません。サーバーPCの常駐モニターでパスワードを設定するか、許可してもらってください"}
    if left:
        return {"ok": False, "error": f"間違いが続いたので、しばらく入力を止めています(あと {left // 60 + 1} 分)。サーバーPCで許可してもらうこともできます", "locked": left}
    pepper = _pepper(False) if p.get("pepper") else None
    if p.get("pepper") and pepper is None:
        return {"ok": False, "error": "サーバーPCでパスワードを設定し直す必要があります。サーバーPCで許可してもらってください"}
    ok = bool(pw) and len(pw) <= MAX_LEN and hmac.compare_digest(
        _derive(pw, base64.b64decode(p["salt"]), int(p.get("iter", ITER)), pepper), base64.b64decode(p["hash"]))
    i = dev_id(tok)
    with _LOCK:
        d = _load()
        r = d["devices"].get(i)
        if r is None:
            r = d["devices"][i] = {"name": name, "ip": ip, "first": _now(), "allowed": False, "tries": 0}
        r.update(ip=ip, name=name, last=_now())
        if ok:
            r.update(allowed=True, how="パスワード", allowed_at=_now(), allowed_by=by)
            _ip_fail.pop(ip, None)
            _last_wrong.pop(i, None)
            _hist("PCを許可(パスワードが合った)", by)
            _save()
            print(f"接続を許可しました(パスワードが合った): {by}")
            return {"ok": True}
        r["tries"] = int(r.get("tries") or 0) + 1
        r["last_try"] = _now()
        _last_wrong[i] = pw[:64]
        now = time.time()
        f = [t for t in _ip_fail.get(ip, []) if now - t < IP_LOCK_WINDOW] + [now]
        _ip_fail[ip] = f
        _all_fail[:] = [t for t in _all_fail if now - t < ALL_LOCK_WINDOW] + [now]
        msg = "パスワードが違います"
        if len(f) >= IP_LOCK_FAILS:
            _ip_lock[ip] = now + IP_LOCK_SEC
            _ip_fail[ip] = []
            _hist(f"パスワードの間違いが{IP_LOCK_FAILS}回続いたので{IP_LOCK_SEC // 60}分止めた", by)
            print(f"注意: {by} からのパスワードの間違いが{IP_LOCK_FAILS}回続いたので、{IP_LOCK_SEC // 60}分 入力を止めました。"
                  "心当たりが無ければ 常駐モニター →「接続PCと許可」で確認してください")
            msg += f"。{IP_LOCK_FAILS}回続いたので {IP_LOCK_SEC // 60} 分 入力を止めます"
        else:
            msg += f"(あと {IP_LOCK_FAILS - len(f)} 回間違えると しばらく止まります)"
        if len(_all_fail) >= ALL_LOCK_FAILS and _all_lock[0] < now:
            _all_lock[0] = now + ALL_LOCK_SEC
            _all_fail.clear()
            _hist(f"全体でパスワードの間違いが多いので{ALL_LOCK_SEC // 60}分止めた", "サーバー")
            print(f"注意: パスワードの間違いが多いので、{ALL_LOCK_SEC // 60}分 すべての PC の入力を止めました。常駐モニター →「接続PCと許可」で確認してください")
        _save()
    time.sleep(0.5)
    return {"ok": False, "error": msg}


# ───────── サーバーPC(常駐モニター)から ─────────
def set_device(i: str, on: bool, by: str) -> dict:
    with _LOCK:
        d = _load()
        r = d["devices"].get(i)
        if not r:
            return {"ok": False, "error": "その PC が見つかりません(一覧を開き直してください)"}
        if bool(r.get("allowed")) == bool(on):
            return {"ok": True}
        if on:
            r.update(allowed=True, how="サーバーPCでチェック", allowed_at=_now(), allowed_by=by)
            _last_wrong.pop(i, None)
        else:
            r.update(allowed=False, how="", revoked_at=_now(), revoked_by=by)
        _hist("PCを許可" if on else "PCの許可を取り消した", by, f"{r.get('name')}({r.get('ip')})")
        _save()
    print(f"接続の許可: {r.get('name')}({r.get('ip')}) を{'許可しました' if on else '取り消しました'} ← {by}")
    return {"ok": True}


def set_ip(ip: str, on: bool, by: str) -> dict:
    """接続PC(IP ごとの一覧)のチェック。その IP で最後に来た端末を許可・取り消し。端末がまだ無ければ、7日以内に来た最初の端末を許可する"""
    with _LOCK:
        d = _load()
        devs = [(k, r) for k, r in d["devices"].items() if r.get("ip") == ip]
        if not on:
            d["ips"].pop(ip, None)
            for k, r in devs:
                if r.get("allowed"):
                    set_device(k, False, by)
            return {"ok": True}
        if devs:
            k, _ = max(devs, key=lambda x: x[1].get("last", ""))
            return set_device(k, True, by)
        d["ips"][ip] = {"at": _now(), "by": by, "until": (datetime.now() + timedelta(days=7)).isoformat(timespec="seconds")}
        _hist("PCを許可(次にこの IP から来た PC)", by, ip)
        _save()
    return {"ok": True, "pending": True}


def admin() -> dict:
    now = time.time()
    with _LOCK:
        d = _load()
        devs = []
        for k, r in d["devices"].items():
            devs.append({"id": k, "name": r.get("name"), "ip": r.get("ip"), "first": r.get("first"), "last": r.get("last"),
                         "allowed": bool(r.get("allowed")), "how": r.get("how") or "", "allowed_at": r.get("allowed_at"),
                         "allowed_by": r.get("allowed_by"), "tries": int(r.get("tries") or 0), "last_try": r.get("last_try"),
                         "last_wrong": _last_wrong.get(k), "locked": _locked(r.get("ip") or "")})
        devs.sort(key=lambda x: (x["allowed"], x.get("last") or ""), reverse=False)
        devs.sort(key=lambda x: x.get("last") or "", reverse=True)
        ips = [{"ip": k, **v} for k, v in d["ips"].items()]
        hist = list(d["history"][:100])
    return {"password": password_state(), "devices": devs, "pre_ips": ips, "history": hist, "open_no_password": _load().get("open_no_password") is True,
            "all_locked": int(max(_all_lock[0] - now, 0)), "min_len": MIN_LEN}


def ip_states() -> dict:
    """接続PC の一覧用: IP → 許可(その IP で最後に来た端末の状態)"""
    out: dict = {}
    with _LOCK:
        d = _load()
        for r in sorted(d["devices"].values(), key=lambda r: r.get("last") or ""):
            out[r.get("ip")] = {"allowed": bool(r.get("allowed")), "tries": int(r.get("tries") or 0), "name": r.get("name")}
        for ip in d["ips"]:
            out.setdefault(ip, {"allowed": True, "pending": True, "name": d["ips"][ip].get("pc")})
    return out


def state_for(tok: Optional[str], ip: str) -> dict:
    """許可されていない PC の画面用(パスワードの有無・止まっているか)"""
    with _LOCK:
        p = _load()["password"]
        left = _locked(ip)
    return {"allowed": is_allowed(tok), "password_set": bool(p), "locked": left}
