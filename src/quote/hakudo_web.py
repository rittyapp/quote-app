"""白銅ネットサービスで材料の見積を取る(2026-10-29 ユーザー指示)

図面詳細の「材料候補」の 商品コード・加工コード・サイズ・員数 で、白銅のWeb見積(N1003_01)を裏で実行して金額を返す。
白銅のページは開かない。Python の標準ライブラリだけで動く(pip 不要)。

ログイン:
  - アカウントは Windows の資格情報マネージャー(汎用資格情報)から読む。ファイル・画面・ログには出さない
  - 資格情報の名前は config/material_suppliers.yaml の hakudo.web.credential(無ければ名前に hakudo / 白銅 が入る物を探す)
  - 白銅のログインは Microsoft の共通ログイン(Azure AD B2C)。ブラウザと同じ手順を踏む
  - 資格情報が無い・ログインできない時は お試し(ゲスト)見積 にする(結果に logged_in: False と書く)
見積:
  - ログイン時は「見積りをする」(N1003E01)。白銅の見積り履歴に1件登録される(注文ではない)
  - ゲスト時は「下記注意書きに同意して見積りをする」(N1003E10)。参考価格
アクセスは1回の見積で数回だけ(人が画面で操作するのと同じ程度)。続けて取る時は間を空ける。
"""
from __future__ import annotations

import html
import json
import re
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from typing import Optional

BASE = "https://netservice.hakudo.co.jp"
QUOTE_PAGE = BASE + "/N1003/N1003_01"
LOGIN_PAGE = BASE + "/N1001/N1001_02?return_path=%2FN1003%2FN1003_01"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
MIN_INTERVAL_SEC = 1.11           # 白銅への連続アクセスの間隔(2026-10-30 ユーザー指示 3秒 → 1.11秒)
SESSION_TTL_SEC = 20 * 60         # ログインし直すまでの時間

_lock = threading.Lock()
_sess = {"opener": None, "at": 0.0, "logged_in": False, "last": 0.0, "user": ""}


def _dbg(msg: str) -> None:
    """動きの記録(パスワード・メールアドレスは書かない)。【6】DATA/.cache/hakudo_web.log"""
    try:
        from .paths import CACHE
        CACHE.mkdir(parents=True, exist_ok=True)
        p = CACHE / "hakudo_web.log"
        if p.exists() and p.stat().st_size > 300_000:
            p.write_text("", encoding="utf-8")
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%m/%d %H:%M:%S} {msg}\n")
    except Exception:  # noqa: BLE001
        pass


class LoginError(Exception):
    pass


# ---------------- Windows 資格情報マネージャー ----------------
def _adv():
    """advapi32 の Cred* 関数と CREDENTIAL 構造体(Windows だけ)"""
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                    ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                    ("CredentialBlob", ctypes.POINTER(ctypes.c_char)), ("Persist", wintypes.DWORD),
                    ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]
    P = ctypes.POINTER(CREDENTIAL)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(P)]
    adv.CredReadW.restype = wintypes.BOOL
    adv.CredEnumerateW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.POINTER(P))]
    adv.CredEnumerateW.restype = wintypes.BOOL
    adv.CredFree.argtypes = [ctypes.c_void_p]
    adv.CredWriteW.argtypes = [P, wintypes.DWORD]
    adv.CredWriteW.restype = wintypes.BOOL
    adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    adv.CredDeleteW.restype = wintypes.BOOL
    return ctypes, wintypes, adv, P


def _unpack(ctypes, c) -> tuple[str, str]:
    raw = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize) if c.CredentialBlobSize else b""
    try:
        pw = raw.decode("utf-16-le") if len(raw) % 2 == 0 else raw.decode("utf-8")
    except UnicodeDecodeError:
        pw = raw.decode("utf-8", "replace")
    return (c.UserName or ""), pw


def _cred_read(target: str) -> Optional[tuple[str, str]]:
    if sys.platform != "win32" or not target:
        return None
    ctypes, wintypes, adv, P = _adv()
    for typ in (1, 2):                              # 1 = 汎用資格情報 / 2 = Windows資格情報(ドメイン)
        p = P()
        if adv.CredReadW(target, typ, 0, ctypes.byref(p)):
            try:
                return _unpack(ctypes, p.contents)
            finally:
                adv.CredFree(p)
    return None


def _cred_find(names: list[str]) -> Optional[tuple[str, str, str]]:
    """資格情報を探す → (名前, ユーザー, パスワード)。決めた名前 → 名前に hakudo / 白銅 が入る物"""
    for n in names:
        r = _cred_read(n)
        if r and r[0] and r[1]:
            return n, r[0], r[1]
    if sys.platform != "win32":
        return None
    ctypes, wintypes, adv, P = _adv()
    for pat in ("*hakudo*", "*白銅*"):
        cnt, arr = wintypes.DWORD(), ctypes.POINTER(P)()
        if not adv.CredEnumerateW(pat, 0, ctypes.byref(cnt), ctypes.byref(arr)):
            continue
        try:
            for i in range(cnt.value):
                c = arr[i].contents
                u, pw = _unpack(ctypes, c)
                if u and pw:
                    return c.TargetName, u, pw
        finally:
            adv.CredFree(arr)
    return None


APP_CRED = "自動見積もり-白銅"          # アプリの入力画面で保存する資格情報の名前(2026-12-19)


def _cred_write(target: str, user: str, pw: str, what: str = "白銅ネットサービス") -> None:
    """汎用資格情報に保存(このPC・このWindowsユーザーだけが読める。資格情報マネージャーで見える・消せる)"""
    if sys.platform != "win32":
        raise RuntimeError("Windows でだけ保存できます")
    ctypes, wintypes, adv, P = _adv()
    CRED = P._type_
    blob = pw.encode("utf-16-le")
    buf = ctypes.create_string_buffer(blob, len(blob))
    c = CRED()
    c.Type = 1                                   # CRED_TYPE_GENERIC
    c.TargetName = target
    c.UserName = user
    c.Comment = f"自動見積もり作成: {what}(アプリの入力画面で保存)"
    c.CredentialBlobSize = len(blob)
    c.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
    c.Persist = 2                                # CRED_PERSIST_LOCAL_MACHINE(再起動しても残る)
    if not adv.CredWriteW(ctypes.byref(c), 0):
        raise OSError(f"資格情報マネージャーに保存できませんでした(エラー {ctypes.get_last_error()})")


def _cred_delete(target: str) -> bool:
    if sys.platform != "win32":
        return False
    ctypes, wintypes, adv, P = _adv()
    return bool(adv.CredDeleteW(target, 1, 0))


def save_account(user: str, pw: str, cfg: Optional[dict] = None) -> dict:
    """アプリの入力画面から: 白銅に実際にログインしてみて、できた時だけ資格情報マネージャーに保存する(2026-12-19 ユーザー指示)"""
    user, pw = (user or "").strip(), pw or ""
    if not user or not pw:
        return {"ok": False, "message": "メールアドレスとパスワードを入れてください"}
    try:
        _login(_new_opener(), user, pw)
    except LoginError as ex:
        return {"ok": False, "fix": "入力", "message": f"{ex}。メールアドレスとパスワードを確かめてください(保存はしていません)"}
    except Exception as ex:  # noqa: BLE001
        return {"ok": False, "fix": "通信", "message": f"白銅につながりませんでした({type(ex).__name__})。ネットワークを確認してください(保存はしていません)"}
    target = (((cfg or {}).get("web") or {}).get("credential")) or APP_CRED
    try:
        _cred_write(target, user, pw)
    except Exception as ex:  # noqa: BLE001
        return {"ok": False, "fix": "アプリ", "message": f"ログインはできましたが保存できませんでした: {ex}"}
    reset_session()
    print("白銅のアカウントを確かめて、Windows の資格情報マネージャーに保存しました")
    return {"ok": True, "message": "白銅にログインできました。Windows の資格情報マネージャーに保存しました(次からは自動でログインします)",
            "status": credential_status(cfg)}


def delete_account(cfg: Optional[dict] = None) -> dict:
    target = (((cfg or {}).get("web") or {}).get("credential")) or APP_CRED
    ok = _cred_delete(target)
    reset_session()
    left = credential_status(cfg)
    msg = "アプリで保存した白銅のアカウントを消しました" if ok else "アプリで保存した白銅のアカウントはありませんでした"
    if left.get("found"):
        msg += f"。ただし別の名前({left['name']})でも登録されているので、それを使います。消すには Windows の「資格情報マネージャー」から"
    return {"ok": True, "message": msg, "status": left}


def credential_status(cfg: Optional[dict] = None) -> dict:
    """画面用: 資格情報があるか(パスワードは返さない)"""
    f = _cred_find(_cred_names(cfg))
    if not f:
        return {"found": False, "names": _cred_names(cfg)}
    user = f[1]
    masked = (user[:2] + "…" + user[user.find("@"):]) if "@" in user else (user[:2] + "…")
    return {"found": True, "name": f[0], "user": masked}


def _cred_names(cfg: Optional[dict]) -> list[str]:
    w = ((cfg or {}).get("web") or {})
    names = [w.get("credential")] if w.get("credential") else []
    return names + [APP_CRED, "https://pro002hkd.b2clogin.com", "https://netservice.hakudo.co.jp",      # ユーザーが登録した名前(2026-10-29)
                    "pro002hkd.b2clogin.com", "netservice.hakudo.co.jp", "白銅", "hakudo"]


# ---------------- HTTP ----------------
def _new_opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def _req(op, url, data=None, headers=None, method=None, timeout=40):
    h = {"User-Agent": UA, "Accept-Language": "ja,en;q=0.8"}
    h.update(headers or {})
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode("utf-8")
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    wait = MIN_INTERVAL_SEC - (time.time() - _sess["last"])
    if wait > 0:
        time.sleep(min(wait, MIN_INTERVAL_SEC))
    r = op.open(urllib.request.Request(url, data=data, headers=h, method=method), timeout=timeout)
    body = r.read().decode("utf-8", "replace")
    _sess["last"] = time.time()
    return r.geturl(), body


class _Form(HTMLParser):
    """最初の <form> の入力欄(name → value)と action"""
    def __init__(self, form_id=None):
        super().__init__()
        self.form_id, self.inside, self.done = form_id, False, False
        self.action, self.fields, self.ta = "", [], None

    def handle_starttag(self, tag, a):
        a = dict(a)
        if tag == "form" and not self.done and (self.form_id is None or a.get("id") == self.form_id):
            self.inside, self.action = True, a.get("action") or ""
        elif self.inside and tag == "input" and a.get("name"):
            t = (a.get("type") or "text").lower()
            if t in ("checkbox", "radio") and "checked" not in a:
                return
            if t in ("submit", "button", "image", "file"):
                return
            self.fields.append([a["name"], a.get("value") or ""])
        elif self.inside and tag == "textarea" and a.get("name"):
            self.ta = [a["name"], ""]
            self.fields.append(self.ta)
        elif self.inside and tag == "select" and a.get("name"):
            self.fields.append([a["name"], ""])
            self._sel = self.fields[-1]
        elif self.inside and tag == "option" and "selected" in a and getattr(self, "_sel", None):
            self._sel[1] = a.get("value") or ""

    def handle_data(self, d):
        if self.ta is not None:
            self.ta[1] += d

    def handle_endtag(self, tag):
        if tag == "textarea":
            self.ta = None
        if tag == "form" and self.inside:
            self.inside, self.done = False, True


def _form(body: str, form_id=None) -> _Form:
    f = _Form(form_id)
    f.feed(body)
    return f


# ---------------- ログイン(Azure AD B2C) ----------------
def _login(op, user: str, pw: str) -> None:
    url, body = _req(op, LOGIN_PAGE)
    _dbg(f"ログイン1: {urllib.parse.urlsplit(url).netloc}{urllib.parse.urlsplit(url).path[:60]} SETTINGS={'var SETTINGS' in body}")
    if "b2clogin.com" not in url:
        cds = _delivery_codes(op)
        if cds and cds != ["000"]:
            return                               # もうログインしている
        raise LoginError("白銅のログイン画面が開けませんでした")
    i = body.find("var SETTINGS")
    blk = body[i:i + 20000] if i >= 0 else ""

    def pick(name):                                   # SETTINGS は JSON ではなく JS なので、項目を1つずつ取る
        m = re.search(r'["\']?' + name + r'["\']?\s*:\s*"((?:[^"\\]|\\.)*)"', blk)
        return json.loads('"' + m.group(1) + '"') if m else ""
    tenant, policy, tx, csrf = pick("tenant"), pick("policy"), pick("transId"), pick("csrf")
    _dbg(f"ログイン1b: tenant={tenant} policy={policy} tx={'あり' if tx else 'なし'} csrf={'あり' if csrf else 'なし'}")
    if not (tenant and policy and tx and csrf):
        raise LoginError("白銅のログイン画面の形が変わっています(SETTINGS の項目が無い)")
    host = urllib.parse.urlsplit(url)
    root = f"{host.scheme}://{host.netloc}"
    q = urllib.parse.urlencode({"tx": tx, "p": policy})
    _, r = _req(op, f"{root}{tenant}/SelfAsserted?{q}",
                data={"request_type": "RESPONSE", "email": user, "password": pw},
                headers={"X-CSRF-TOKEN": csrf, "X-Requested-With": "XMLHttpRequest", "Referer": url,
                         "Accept": "application/json, text/javascript, */*; q=0.01"})
    try:
        st = json.loads(r)
    except ValueError:
        st = {"status": "?", "message": r[:200]}
    _dbg(f"ログイン2: SelfAsserted status={st.get('status')} message={str(st.get('message') or '')[:120]}")
    if str(st.get("status")) != "200":
        raise LoginError("白銅にログインできませんでした: " + str(st.get("message") or st.get("status")))
    q2 = urllib.parse.urlencode({"rememberMe": "false", "csrf_token": csrf, "tx": tx, "p": policy})
    _, page = _req(op, f"{root}{tenant}/api/CombinedSigninAndSignup/confirmed?{q2}", headers={"Referer": url})
    f = _form(page)
    _dbg(f"ログイン3: 戻り先 {urllib.parse.urlsplit(html.unescape(f.action or '')).path} 項目 {[k for k, _ in f.fields]}")
    if not f.action or not f.fields:
        raise LoginError("白銅のログインの戻り先が見つかりません")
    url3, body3 = _req(op, html.unescape(f.action), data=dict(f.fields), headers={"Referer": root + "/"})
    cds = _delivery_codes(op)
    _dbg(f"ログイン4: {urllib.parse.urlsplit(url3).path} お届け先 {cds[:5]}")
    if not cds or cds == ["000"]:
        raise LoginError("ログイン後もゲストのままです")


def _delivery_codes(op) -> list:
    """お届け先の一覧(ゲストは ["000"] だけ)"""
    _, nj = _req(op, BASE + "/api/N2001Api/Search", data=json.dumps({"NonyusmKana": "", "Nonyusm": ""}).encode("utf-8"),
                 headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest", "Referer": QUOTE_PAGE})
    try:
        return [str(x.get("RiyoNonyusCd") or "") for x in (json.loads(nj).get("Details") or [])]
    except (ValueError, AttributeError):
        return []


def _session(cfg: Optional[dict], want_login: bool = True):
    now = time.time()
    if _sess["opener"] and now - _sess["at"] < (SESSION_TTL_SEC if _sess["logged_in"] else 120):
        return _sess["opener"], _sess["logged_in"], (None if _sess["logged_in"] else _sess.get("note"))
    op, logged, err = _new_opener(), False, None
    if want_login:
        c = _cred_find(_cred_names(cfg))
        if not c:
            err = "Windows の資格情報マネージャーに白銅のアカウントが見つからないので、お試し(ゲスト)見積です"
        else:
            try:
                _login(op, c[1], c[2])
                logged = True
            except Exception as ex:  # noqa: BLE001
                _dbg(f"ログインできませんでした: {type(ex).__name__}: {ex}")
                err = f"{ex}。お試し(ゲスト)見積にしました"
                op = _new_opener()
    _sess.update({"opener": op, "at": now, "logged_in": logged, "note": err})
    return op, logged, err


def reset_session() -> None:
    _sess.update({"opener": None, "at": 0.0, "logged_in": False})


# ---------------- 見積 ----------------
def _nfkc(s) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


def _sizes(size: str) -> list[str]:
    t = _nfkc(size).lower().replace("×", "x").replace("*", "x")
    return [p.strip() for p in t.split("x") if p.strip()]


def _text(body: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", body)
    t = re.sub(r"(?s)<[^>]+>", "\n", t)
    t = html.unescape(t)
    return "\n".join(x.strip() for x in t.splitlines() if x.strip())


class _Ids(HTMLParser):
    """id の付いた要素の文字(結果の欄は PL_TANKA などの span に入る)"""
    def __init__(self):
        super().__init__()
        self.vals, self.stack, self.errs, self._err = {}, [], [], None

    def handle_starttag(self, tag, a):
        a = dict(a)
        if tag == "input" and a.get("id"):
            self.vals.setdefault(a["id"], a.get("value") or "")
            return
        if tag in ("br", "img", "hr", "meta", "link"):
            return
        self.stack.append([tag, a.get("id"), ""])
        if "p-order__errorArea__text" in (a.get("class") or ""):
            self._err = len(self.stack)

    def handle_data(self, d):
        for x in self.stack:
            if x[1]:
                x[2] += d
        if self._err:
            self.errs.append(d)

    def handle_endtag(self, tag):
        while self.stack:
            t, i, txt = self.stack.pop()
            if i:
                self.vals.setdefault(i, re.sub(r"\s+", " ", txt).strip())
            if self._err and len(self.stack) < self._err:
                self._err = None
            if t == tag:
                break


def web_no(body: str) -> str:
    """見積した後の画面に入っている Web見積番号(W+数字。画面の中の webMitrNo)。無ければ空(2026-12-24)"""
    m = re.search(r"""webMitrNo\s*=\s*["'&#;quot39]*(W?\d{6,12})\b""", body)
    return m[1] if m else ""


def _parse_result(body: str) -> dict:
    p = _Ids()
    p.feed(body)
    v = p.vals

    def yen(x):
        try:
            return int(str(x).replace(",", "").strip())
        except ValueError:
            return None
    out = {"unit_price": yen(v.get("PL_TANKA", "")), "unit_name": (v.get("PL_TANKA_TANI") or "").replace("円", "").lstrip("/"),
           "total": yen(v.get("PL_GOKEI", "")), "deadline": v.get("PL_SHIME_JIKOK") or "", "delivery": v.get("PL_NOKI") or "",
           "stock": v.get("PL_ZAIK_MEYASU") or "", "process_name": v.get("PL_SETDN_KAKO_MEI") or v.get("HD_SETDN_KAKO_NM") or "",
           "tolerance": v.get("PL_KAKO_KOSA") or "", "size_guide": (v.get("PL_SNPO_GUID") or "").strip("()"),
           "shipping": v.get("PL_UNCHN") or "", "product_name": v.get("HD_SHHN_NM") or ""}
    note = (v.get("PL_TYUI_JIKO") or "").replace("注意事項：", "").strip()
    errs = [e.strip() for e in "".join(p.errs).split("\n") if e.strip()]
    out["messages"] = list(dict.fromkeys(errs + ([note] if note else [])))[:6]
    for k in list(out):
        if out[k] in ("", None) and k not in ("unit_price", "total"):
            out.pop(k)
    return out


def quote(code: str, process_code: str, size: str, qty, cfg: Optional[dict] = None, delivery: str = "") -> dict:
    """白銅のWeb見積を1件取る。戻り値: {ok, unit_price, unit_name, total, delivery, ..., logged_in, error}"""
    code, pc, parts = _nfkc(code), _nfkc(process_code).upper(), _sizes(size)
    try:
        qty = int(float(qty))
    except (TypeError, ValueError):
        qty = 0
    base = {"code": code, "process_code": pc, "size": size, "qty": qty, "at": datetime.now().isoformat(timespec="seconds"), "source": "web"}
    if not code or not parts or qty <= 0:
        return {**base, "ok": False, "error": "商品コード・サイズ・員数が足りません"}
    with _lock:
        try:
            op, logged, note = _session(cfg)
            _, page = _req(op, QUOTE_PAGE)
            f = _form(page)
            if not f.fields:
                reset_session()
                return {**base, "ok": False, "error": "白銅の見積画面が読めませんでした"}
            fields = dict(f.fields)
            plist = _products_op(op)
            _dbg(f"商品一覧 {len(plist)} 件 / ログイン {logged}")
            find = lambda c: next((x for x in plist if x.get("shhnCd") == c), None)   # noqa: E731
            info = find(code)
            alias = {**{str(k): str(v) for k, v in (((cfg or {}).get("web") or {}).get("code_alias") or {}).items()},
                     **(learned().get("code") or {})}
            if not info and alias.get(code) and find(alias[code]):
                base["code_asked"], code = code, alias[code]          # 一覧に無いコード → config の code_alias の代わりのコード
                base["code"] = code
                info = find(code)
            if not info:
                near = [f"{x['shhnCd']} {x.get('shhnm', '')}" for x in plist if str(x.get("shhnCd", ""))[:3] == code[:3]][:4]
                return {**base, "ok": False, "logged_in": logged,
                        "error": (f"商品コード {code} は白銅のWeb見積の商品一覧にありません" + (f"(近い物: {' / '.join(near)})" if near else ""))
                        if plist else "白銅の商品一覧が読めませんでした"}
            # 寸法の欄(商品・加工で 厚さx巾x長さ / 外径x長さ などが変わる)
            _, sj = _req(op, BASE + "/N1003/GetSnpoInputItems", data=json.dumps({"ShhnCd": code, "SetdnKakoCd": pc}).encode("utf-8"),
                         headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"})
            try:
                sn = json.loads(sj)
            except ValueError:
                sn = {}
            if sn.get("status") != "SUCCESS":
                return {**base, "ok": False, "logged_in": logged, "error": f"加工コード {pc} が商品 {code} で使えません"}
            slots = ["mitrModel.Kihsnpoc"] + (["mitrModel.Snpo1"] if sn.get("dispSnpo1") else []) + (["mitrModel.Snpo2"] if sn.get("dispSnpo2") else [])
            nk = _label_n(sn.get("kihsnpoYosoMei"))           # 基本寸法の欄に入る数(「厚さx辺」なら2つ。2026-10-30)
            if len(parts) == len(slots) + nk - 1 and nk > 1:
                parts = ["x".join(parts[:nk])] + parts[nk:]
            if len(parts) != len(slots):
                return {**base, "ok": False, "logged_in": logged,
                        "error": f"サイズの数が合いません(白銅は {sn.get('snpoGuid') or len(slots)}。入力は {size})"}
            fields.update({
                "mitrModel.ShhnCd": code, "mitrModel.ShhnCdValue": code, "mitrModel.ShhnMei": info.get("shhnm") or "",
                "mitrModel.HinshL3Cd": info.get("hinshL3Cd") or "", "mitrModel.KeijoL3Cd": info.get("keijoL3Cd") or "",
                "mitrModel.SeihinFlg": info.get("seihinFlg") or "",
                "mitrModel.SetdnKakoCd": pc, "mitrModel.SetdnKakoCdValue": pc,
                "mitrModel.SnpoGuid": sn.get("snpoGuid") or "", "mitrModel.Inzu": str(qty),
                "mitrModel.DispKihsnpo": "true", "mitrModel.DispSnpo1": "true" if sn.get("dispSnpo1") else "false",
                "mitrModel.DispSnpo2": "true" if sn.get("dispSnpo2") else "false",
                "mitrModel.KihsnpoYosoMei": sn.get("kihsnpoYosoMei") or "", "mitrModel.Snpo1YosoMei": sn.get("snpo1YosoMei") or "",
                "mitrModel.Snpo2YosoMei": sn.get("snpo2YosoMei") or "", "mitrModel.ChKijunmenSeal": fields.get("mitrModel.ChKijunmenSeal") or "false",
            })
            for k, v in zip(slots, parts):
                fields[k] = v
            # お届け先(必須): ゲストは 000。ログイン時は画面の既定、無ければ一覧の1番目
            if not logged:
                fields.update({"mitrModel.NonyusCdValue": "000", "mitrModel.NonyusCd": "000"})
            else:
                cds = _delivery_codes(op)
                want = str(delivery or ((cfg or {}).get("web") or {}).get("delivery_code") or "")       # 決めたお届け先(無ければ一覧の1番目)
                cd = want if want in cds else (cds[0] if cds else "")
                _dbg(f"お届け先 {len(cds)} 件 → {cd}")
                if cd:
                    fields.update({"mitrModel.NonyusCdValue": cd, "mitrModel.NonyusCd": cd})
            action = "/N1003/N1003E01" if logged else "/N1003/N1003E10"
            url, res = _req(op, BASE + action, data=fields, headers={"Referer": QUOTE_PAGE, "Origin": BASE})
            try:
                from .paths import CACHE
                (CACHE / "quote_no").mkdir(parents=True, exist_ok=True)
                (CACHE / "quote_no" / "hakudo_result.html").write_text(re.sub(r'(?i)(RequestVerificationToken[^>]*value=")[^"]*', r"\1(伏せ字)", res), encoding="utf-8")   # 最後の1枚だけ(画面の作りを調べるため)
            except OSError:
                pass
            r = _parse_result(res)
            r.update(base)
            no = web_no(res) if logged else ""
            if no:
                r["web_no"] = no
            r["logged_in"] = logged
            r["delivery_code"] = fields.get("mitrModel.NonyusCd") or ""
            if note:
                r["note"] = note
            r["ok"] = r.get("unit_price") is not None
            _dbg(f"見積 {code} {pc} {size} ×{qty}: {'OK ' + str(r.get('unit_price')) if r['ok'] else 'NG ' + ' / '.join(r.get('messages') or [])}")
            if not r["ok"]:
                r["error"] = "金額が出ませんでした" + (": " + " / ".join(r["messages"]) if r.get("messages") else "(白銅の画面で条件を確認してください)")
            return r
        except Exception as ex:  # noqa: BLE001
            reset_session()
            return {**base, "ok": False, "error": f"白銅に接続できませんでした: {type(ex).__name__}: {ex}"}


def per_piece(r: dict) -> Optional[float]:
    """1個あたりの金額(税抜)"""
    if not r or not r.get("ok"):
        return None
    q = r.get("qty") or 0
    if r.get("total") and q:
        return float(r["total"]) / float(q)
    return float(r["unit_price"]) if r.get("unit_price") is not None else None


def key(code, process_code, size, qty) -> str:
    return "|".join([_nfkc(code), _nfkc(process_code).upper(), "x".join(_sizes(size)), str(qty or "")])


# ---------------- 図面詳細の「材料候補」に白銅の入力画面を再現する部品(2026-10-30) ----------------
# 白銅は公開APIが無いので、白銅の見積画面が裏で使っている通信と同じ物を呼ぶ(人が画面で選ぶのと同じ回数・間隔)。
#   商品一覧 /api/N2002Api/SearchAll ・ 加工 /api/N2004Api/Init ・ 基本寸法 /api/N2003Api/Search
#   寸法の欄 /N1003/GetSnpoInputItems ・ お届け先 /api/N2001Api/Search
# 結果は .cache に置いて使い回す(白銅へのアクセスを減らす)。
_JH = {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest", "Referer": QUOTE_PAGE}
_mem: dict = {}
PRODUCTS_TTL = 12 * 3600
LIST_TTL = 7 * 24 * 3600


def _label_n(label) -> int:
    t = _nfkc(label).lower().replace("×", "x")
    return t.count("x") + 1 if t else 1


def _cache_get(name: str, ttl: float):
    m = _mem.get(name)
    if m and time.time() - m[0] < ttl:
        return m[1]
    try:
        from .paths import CACHE
        p = CACHE / f"hakudo_{name}.json"
        if p.exists() and time.time() - p.stat().st_mtime < ttl:
            v = json.loads(p.read_text(encoding="utf-8"))
            _mem[name] = (p.stat().st_mtime, v)
            return v
    except Exception:  # noqa: BLE001
        pass
    return None


def _cache_put(name: str, v) -> None:
    _mem[name] = (time.time(), v)
    try:
        from .paths import CACHE
        CACHE.mkdir(parents=True, exist_ok=True)
        (CACHE / f"hakudo_{name}.json").write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _jpost(op, path: str, payload: dict) -> dict:
    _, t = _req(op, BASE + path, data=json.dumps(payload).encode("utf-8"), headers=_JH)
    try:
        return json.loads(t)
    except ValueError:
        return {}


def _products_op(op) -> list:
    v = _cache_get("products", PRODUCTS_TTL)
    if v:
        return v
    d = _jpost(op, "/api/N2002Api/SearchAll", {"Category": "0", "HanyomCd": ""})
    v = [{"shhnCd": x.get("hakudoShhnCd"), "shhnm": x.get("hakudoShhnm"), "hinshL3Cd": x.get("HinshL3Cd"),
          "keijoL3Cd": x.get("KeijoL3Cd"), "seihinFlg": x.get("SeihinFlg")} for x in (d.get("Details") or [])]
    if v:
        _cache_put("products", v)
    return v


def _cached_call(name: str, k: str, fn, ttl=LIST_TTL, cfg=None):
    allv = _cache_get(name, ttl) or {}
    if k in allv:
        return allv[k]
    with _lock:
        op, _, _ = _session(cfg)
        v = fn(op)
    if v:
        allv = dict(_cache_get(name, ttl) or {})
        allv[k] = v
        _cache_put(name, allv)
    return v


def products(cfg: Optional[dict] = None) -> list:
    """白銅のWeb見積の商品一覧 → [{code, name}]"""
    v = _cache_get("products", PRODUCTS_TTL)
    if not v:
        with _lock:
            op, _, _ = _session(cfg)
            v = _products_op(op)
    return [{"code": x["shhnCd"], "name": x.get("shhnm") or ""} for x in v or [] if x.get("shhnCd")]


def processes(code: str, cfg: Optional[dict] = None) -> list:
    """その商品で選べる加工 → [{code, name}](白銅の画面の加工「選択」と同じ一覧)"""
    code = _nfkc(code)
    if not code:
        return []
    return _cached_call("processes", code, lambda op: [{"code": x.get("SetdnKakoCd"), "name": x.get("SetdnKakom")}
                        for x in (_jpost(op, "/api/N2004Api/Init", {"HakudoShhnCd": code, "HakudoHinOnlyFlg": "2"}).get("Details") or [])
                        if x.get("SetdnKakoCd")], cfg=cfg)


def base_sizes(code: str, cfg: Optional[dict] = None) -> list:
    """その商品の基本寸法(板厚・径など)の候補 → [{size, note}]"""
    code = _nfkc(code)
    if not code:
        return []
    return _cached_call("base_sizes", code, lambda op: [{"size": str(x.get("Kihsnpo") or ""), "note": str(x.get("SeihnJoho") or "")}
                        for x in (_jpost(op, "/api/N2003Api/Search", {"HakudoShhnCd": code, "HakudoZaikhin": ""}).get("Details") or [])
                        if x.get("Kihsnpo")], cfg=cfg)


def size_items(code: str, pc: str, cfg: Optional[dict] = None) -> dict:
    """寸法の欄 → {ok, labels:[...], guide}。基本寸法の欄は「厚さx辺」のように2つ入ることがある"""
    code, pc = _nfkc(code), _nfkc(pc).upper()
    if not (code and pc):
        return {"ok": False}

    def fn(op):
        sn = _jpost(op, "/N1003/GetSnpoInputItems", {"ShhnCd": code, "SetdnKakoCd": pc})
        if sn.get("status") != "SUCCESS":
            return {"ok": False}
        labels = [sn.get("kihsnpoYosoMei") or "基本寸法"] + ([sn.get("snpo1YosoMei") or "寸法1"] if sn.get("dispSnpo1") else []) \
            + ([sn.get("snpo2YosoMei") or "寸法2"] if sn.get("dispSnpo2") else [])
        return {"ok": True, "labels": labels, "guide": sn.get("snpoGuid") or ""}
    return _cached_call("sizes", f"{code}|{pc}", fn, cfg=cfg) or {"ok": False}


def net_message(ex: Exception) -> str:
    """白銅との通信の失敗を、何をすればよいかが分かる1行に"""
    code = getattr(ex, "code", None)
    if code:
        return f"白銅のサーバーが今は答えません(白銅の返事 {code})。時間をおいて開き直してください。このPCで直す所はありません"
    return f"白銅につながりませんでした。設定・通信の確認: サーバーPCがインターネットにつながっているか確かめてください({type(ex).__name__})"


def deliveries(cfg: Optional[dict] = None) -> dict:
    """お届け先 → {logged_in, items:[{code, name}], default}"""
    v = _cache_get("deliveries", 3600)
    want = str(((cfg or {}).get("web") or {}).get("delivery_code") or "")
    if not v:
        with _lock:
            op, logged, _ = _session(cfg)
            if not logged:                                   # お届け先はログインした人だけの一覧。ゲストで聞くと白銅が 500 を返す(2026-12-23)
                return {"logged_in": False, "items": [{"code": "000", "name": "お試し(ゲスト)"}], "default": "000"}
            try:
                d = _jpost(op, "/api/N2001Api/Search", {"NonyusmKana": "", "Nonyusm": ""})
            except OSError:
                reset_session()                              # 次に開いた時は、ログインからやり直す
                raise
        v = [{"code": str(x.get("RiyoNonyusCd") or ""), "name": str(x.get("Nonyusm") or "")} for x in (d.get("Details") or [])]
        if v:
            _cache_put("deliveries", v)
    return {"logged_in": True, "items": v, "default": want if any(x["code"] == want for x in v) else (v[0]["code"] if v else "")}


# ---- 学習: 人が選び直した 商品・加工 を覚えて、次から自動で選ぶ ----
def _learn_path():
    from .paths import DB
    return DB / "hakudo_learn.json"


def learned() -> dict:
    try:
        return json.loads(_learn_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"code": {}, "process": {}}


def learn(ana: dict, chosen: dict) -> bool:
    """解析値(ana)と違う 商品・加工 で見積が取れた → 覚える"""
    a_code, a_pc = _nfkc(ana.get("code")), _nfkc(ana.get("process_code")).upper()
    c_code, c_pc = _nfkc(chosen.get("code")), _nfkc(chosen.get("process_code")).upper()
    if not c_code:
        return False
    d, ch = learned(), False
    d.setdefault("code", {})
    d.setdefault("process", {})
    if a_code and a_code != c_code and d["code"].get(a_code) != c_code:
        d["code"][a_code], ch = c_code, True
    if a_pc and c_pc and a_pc != c_pc and d["process"].get(f"{c_code}|{a_pc}") != c_pc:
        d["process"][f"{c_code}|{a_pc}"], ch = c_pc, True
    if ch:
        try:
            p = _learn_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            return False
    return ch


def _sim(a: str, b: str) -> float:
    import difflib
    return difflib.SequenceMatcher(None, _nfkc(a).lower(), _nfkc(b).lower()).ratio()


def auto_select(ana: dict, cfg: Optional[dict] = None) -> dict:
    """解析値を白銅の一覧に当てはめる。一覧に無ければ 学習 → 設定(code_alias) → 似た物 の順で選び直す。
    戻り値: {code, process_code, size, qty, name, process_name, why:{項目: 理由}, ok}"""
    out = {k: ana.get(k) for k in ("code", "process_code", "size", "qty")}
    why: dict = {}
    plist = products(cfg)
    names = {x["code"]: x["name"] for x in plist}
    code = _nfkc(ana.get("code"))
    L = learned()
    alias = {str(k): str(v) for k, v in (((cfg or {}).get("web") or {}).get("code_alias") or {}).items()}
    if code not in names:
        if L.get("code", {}).get(code) in names:
            out["code"], why["code"] = L["code"][code], f"{code} は一覧に無い → 前に選んだ物"
        elif alias.get(code) in names:
            out["code"], why["code"] = alias[code], f"{code} は一覧に無い → 設定の代わりのコード"
        elif plist:
            pool = [x for x in plist if code and x["code"][:3] == code[:3]] or plist
            ref = " ".join(str(ana.get(k) or "") for k in ("name", "jis", "shape")) or code
            best = max(pool, key=lambda x: _sim(ref, x["name"]) + (0.3 if code and x["code"][:4] == code[:4] else 0))
            out["code"], why["code"] = best["code"], (f"{code} は一覧に無い → 似た商品" if code else "似た商品")
    out["name"] = names.get(_nfkc(out.get("code")), "")
    procs = processes(out.get("code"), cfg) if out.get("code") in names else []
    pc = _nfkc(ana.get("process_code")).upper()
    pcs = {x["code"]: x["name"] for x in procs}
    if procs and pc not in pcs:
        lk = L.get("process", {}).get(f"{out['code']}|{pc}")
        if lk in pcs:
            out["process_code"], why["process_code"] = lk, f"{pc or '(空)'} は使えない → 前に選んだ物"
        else:
            ref = str(ana.get("process_name") or pc)
            best = max(procs, key=lambda x: _sim(ref, x["name"]) + _sim(pc, x["code"]))
            out["process_code"], why["process_code"] = best["code"], f"{pc or '(空)'} はこの商品で使えない → 似た加工"
    out["process_name"] = pcs.get(_nfkc(out.get("process_code")).upper(), "")
    out["why"] = why
    out["ok"] = bool(out.get("code") in names and (not procs or out.get("process_code") in pcs))
    return out
