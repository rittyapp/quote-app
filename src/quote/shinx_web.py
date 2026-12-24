"""シンクスコーポレーション(SHINX WEB)で材料の見積を取る(2026-12-22 ユーザー指示)

- アカウントは白銅と同じ: 入力画面で実際にログインしてみて、できた時だけ Windows の資格情報マネージャーに保存。ファイル・画面・ログには出さない
- 見積はシンクスの「お見積履歴」に残る(人が画面で見積した時と同じ)。注文の画面・ボタンは使わない
- アクセスは人が画面で操作するのと同じ程度(1回ずつ、間隔を空ける)"""
from __future__ import annotations

import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional

from . import hakudo_web as hw
from .hakudo_web import LoginError, _form, _new_opener, _text
from .paths import CACHE, DATA

APP_CRED = "自動見積もり-シンクス"
SESSION_TTL_SEC = 15 * 60
_lock = threading.Lock()
_sess = {"opener": None, "at": 0.0, "last": 0.0}


def config() -> dict:
    from . import fresh
    try:
        return fresh.yaml_load(DATA / "config" / "shinx.yaml", often=True) or {}
    except Exception:  # noqa: BLE001
        return {}


def _base() -> str:
    return str(config().get("base") or "https://www11.shinx-webserv.com/SHINXWEB").rstrip("/")


def _req(op, url, data=None, headers=None, timeout=40):
    h = {"User-Agent": hw.UA, "Accept-Language": "ja,en;q=0.8", **(headers or {})}
    if isinstance(data, (dict, list)):
        data = urllib.parse.urlencode(data).encode("utf-8")
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    gap = float(config().get("interval_sec") or 2)
    wait = gap - (time.time() - _sess["last"])
    if wait > 0:
        time.sleep(min(wait, gap))
    try:
        r = op.open(urllib.request.Request(url, data=data, headers=h), timeout=timeout)
        return r.geturl(), r.read().decode("utf-8", "replace")
    finally:
        _sess["last"] = time.time()


def _logged_in(url: str, body: str) -> bool:
    return "W001000" not in urllib.parse.urlsplit(url).path and "ログアウト" in body


def _login(op, user: str, pw: str) -> tuple:
    """ログインする。できたら (url, ログイン後の画面)。できなければ LoginError"""
    url, body = _req(op, _base().replace("/SHINXWEB", "/shinxweb"))
    forms = [_form("<form" + x) for x in re.split(r"(?i)<form", body)[1:]]
    f = next((x for x in forms if {"LoginID", "Password"} <= {k for k, _ in x.fields}), None)
    if f is None:
        raise LoginError("シンクスのログイン画面の形が変わっています")
    data = dict(f.fields)
    data.update({"LoginID": user, "Password": pw, "btn_login": ""})
    url2, body2 = _req(op, urllib.parse.urljoin(url, f.action), data=data, headers={"Referer": url})
    if not _logged_in(url2, body2):
        m = re.search(r'(?is)class="[^"]*(?:validation-summary|field-validation-error|error)[^"]*"[^>]*>(.*?)</', body2)
        t = re.sub(r"\s+", " ", _text(m.group(1))).strip() if m else ""
        raise LoginError("シンクスにログインできませんでした" + (f": {t[:80]}" if t else ""))
    return url2, body2


def _cred_name() -> str:
    return str(config().get("credential") or APP_CRED)


def credential_status() -> dict:
    c = hw._cred_read(_cred_name())
    return {"found": True, "name": _cred_name(), "user": c[0][:2] + "…"} if c and c[0] and c[1] else {"found": False}


def save_account(user: str, pw: str) -> dict:
    """実際にログインしてみて、できた時だけ保存する(白銅と同じ)"""
    user, pw = (user or "").strip(), pw or ""
    if not user or not pw:
        return {"ok": False, "message": "ログインIDとパスワードを入れてください"}
    op = _new_opener()
    try:
        with _lock:
            _login(op, user, pw)
    except LoginError as ex:
        return {"ok": False, "fix": "入力", "message": f"{ex}。ログインIDとパスワードを確かめてください(保存はしていません)"}
    except Exception as ex:  # noqa: BLE001
        return {"ok": False, "fix": "通信", "message": f"シンクスにつながりませんでした({type(ex).__name__})。ネットワークを確認してください(保存はしていません)"}
    try:
        hw._cred_write(_cred_name(), user, pw, "シンクス")
    except Exception as ex:  # noqa: BLE001
        return {"ok": False, "fix": "アプリ", "message": f"ログインはできましたが保存できませんでした: {ex}"}
    _sess.update(opener=op, at=time.time())
    print("シンクスのアカウントを確かめて、Windows の資格情報マネージャーに保存しました")
    threading.Thread(target=_capture_quiet, daemon=True).start()
    return {"ok": True, "message": "シンクスにログインできました。Windows の資格情報マネージャーに保存しました(次からは自動でログインします)",
            "status": credential_status()}


def delete_account() -> dict:
    ok = hw._cred_delete(_cred_name())
    reset_session()
    return {"ok": True, "message": "保存したシンクスのアカウントを消しました" if ok else "保存したシンクスのアカウントはありませんでした", "status": credential_status()}


def reset_session() -> None:
    _sess.update(opener=None, at=0.0)


def _session():
    """ログイン済みの接続。アカウントが無い・ログインできない時は LoginError"""
    if _sess["opener"] and time.time() - _sess["at"] < SESSION_TTL_SEC:
        return _sess["opener"]
    c = hw._cred_read(_cred_name())
    if not c or not c[0] or not c[1]:
        raise LoginError("シンクスのアカウントが登録されていません")
    op = _new_opener()
    _login(op, c[0], c[1])
    _sess.update(opener=op, at=time.time())
    return op


# ---------------- 見積(在庫品の「お見積・ご注文」と同じ通信) ----------------
# 画面の動き(2026-12-22 に調べた): 材質の一覧 GET api/ZaishitsuList ・ 在庫の板厚 GET api/W002000/Snp1List ・ 作れる範囲と商品 POST api/W002000/GetShohin
#   → 見積実行 POST W002000_zaikomitsumori/Action(ACTNO=ADV)。注文(submitButton=Order)は使わない
PAGE = "W002000_zaikomitsumori"
_ZAI = {510: "11", 511: "12", 528: "13", 534: "14", 2056: "56", 2017: "17", 2120: "20", 4303: "303", 4304: "304", 4313: "3033", 4314: "3044", 4440: "440",
        1061: "61", 3075: "75", 4316: "316", 4356: "3166"}           # 画面の「簡易入力コード」との対応(画面の ExchangeZaiCode と同じ)
FACES = {"K": "001111", "P": "111111", "J": "111111", "Z": "111111"}                               # 加工箇所 T1 T2 W1 W2 L1 L2(4F は W・L、6F は全部)
PROCS = [("K", "４Ｆ"), ("P", "６Ｆ"), ("I", "１Ｆ"), ("U", "２Ｆ"), ("Y", "３Ｆ"), ("W", "５Ｆ"), ("L", "４Ｆ（指定）"), ("J", "６Ｆ２Ｇ"), ("Z", "６Ｆ４Ｇ"), ("C", "AL板　切断"), ("M", "AL板　円形切断"),
         ("D", "AL丸棒　切断"), ("B", "SUS板 切断")]                    # 画面の加工方法(リング切断・定尺は寸法の意味が違うので入れていない)
PICK_FACES = "IUYWL"                                                 # 加工箇所を自分で選ぶ加工方法
_lists: dict = {}


def _json(op, path, data=None):
    h = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json", "Referer": f"{_base()}/{PAGE}"}
    if data is not None:
        h["Content-Type"] = "application/json"
        data = json.dumps(data).encode("utf-8")
    url, body = _req(op, f"{_base()}/{path}", data=data, headers=h)
    try:
        return json.loads(body)
    except ValueError:
        if not _logged_in(url, body) and "LoginID" in body:
            raise SessionLost from None
        raise PageError(f"{path.split('?')[0]} の返事が読めません") from None


class SessionLost(Exception):
    pass


class PageError(Exception):
    """画面の作りが変わっている(アプリの修正が必要)"""


def _list(op, path):
    """材質・板厚の一覧は半日使い回す(アクセスを減らす)"""
    hit = _lists.get(path)
    if not hit or time.time() - hit[0] > 12 * 3600:
        hit = _lists[path] = (time.time(), _json(op, path))
    return hit[1]


def deliveries(body: str) -> list:
    """納品先の候補 [(コード, 名前)]"""
    d: dict = {}
    for i, k, v in re.findall(r'mstNohinsakiList\[(\d+)\]\[([01])\]\s*=\s*"((?:[^"\\]|\\.)*)"', body):
        d.setdefault(i, {})[k] = html.unescape(v)
    return [(x["0"], x["1"]) for x in d.values() if len(x) == 2]


def _pick_delivery(cands: list, want: str) -> Optional[tuple]:
    n = lambda s: re.sub(r"\s", "", unicodedata.normalize("NFKC", str(s))).upper()   # noqa: E731
    return next((c for c in cands if n(want) == n(c[1])), None) or next((c for c in cands if n(want) in n(c[1])), None)


def _result(body: str) -> dict:
    """見積実行の後の画面 → 単価・金額・納期・出荷センター"""
    b = re.sub(r"(?is)<(script|style|option).*?</\1>", " ", body)
    t = html.unescape(re.sub(r"(?s)<[^>]+>", "\n", b)).replace("\xa0", " ")
    ls = [x.strip() for x in t.splitlines() if x.strip()]
    s = "\n".join(ls)
    u = re.search(r"[@＠]\s*([\d,]+(?:\.\d+)?)", s)
    if not u:
        return {}
    a = re.search(r"[¥￥\\]\s*([\d,]+)", s[u.end():])
    rest = s[u.end() + (a.end() if a else 0):].splitlines()
    rest = [x for x in rest if x and not re.fullmatch(r"[\d,.\s¥￥\\]+", x)]
    num = lambda x: float(x.replace(",", ""))   # noqa: E731
    dl = next((i for i, x in enumerate(rest[:4]) if re.search(r"受注|日|打合|打ち合|納期|締", x)), None)
    return {"unit_price": round(num(u[1])), "total": round(num(a[1])) if a else None,
            "delivery": rest[dl] if dl is not None else "", "center": rest[dl + 1] if dl is not None and len(rest) > dl + 1 and len(rest[dl + 1]) <= 8 else ""}


def _message(body: str) -> str:
    """見積できなかった時に画面が出す文(vMSG)"""
    for m in re.findall(r"""vMSG\s*=\s*(['"])(.*?)\1\s*;""", body, re.S):
        t = re.sub(r"\s+", " ", html.unescape(m[1]).replace("\\n", " ").replace("\\r", "")).strip()
        if t:
            return t
    return ""


def _ng(kind: str, err: str) -> dict:
    return {"ok": False, "kind": kind, "error": err[:160], "at": datetime.now().isoformat(timespec="seconds")}


def materials(proc: str) -> list:
    """その加工方法で選べる材質 [{code(簡易入力コード), name}]"""
    with _lock:
        z = _list(_session(), f"api/ZaishitsuList/?id={proc}&from=")
    return [{"code": _ZAI.get(_int(x.get("Value"))) or str(_int(x.get("Value"))), "name": unicodedata.normalize("NFKC", str(x.get("Text") or "")).strip()} for x in z]


def stock(proc: str, mat: str) -> list:
    """在庫の板厚・径"""
    with _lock:
        op = _session()
        z = _zai(op, proc, mat)
        return [str(x.get("Snp1") or "").strip() for x in _list(op, f"api/W002000/Snp1List/{urllib.parse.quote(str(z['Value']).strip())}")] if z else []


def _zai(op, proc: str, mat: str) -> Optional[dict]:
    return next((z for z in _list(op, f"api/ZaishitsuList/?id={proc}&from=") if (_ZAI.get(_int(z.get("Value"))) or str(_int(z.get("Value")))) == mat), None)


def _width(s: str) -> int:
    """シンクスの画面と同じ数え方(半角・半角カナ 1、全角 2)"""
    return sum(1 if ord(c) < 0x81 or 0xFF61 <= ord(c) < 0xFFA0 else 2 for c in s)


def _sjis(c: str) -> bool:
    try:
        return bool(c.encode("cp932"))
    except UnicodeEncodeError:
        return False


def order_no(drawing_no) -> str:
    """図番 → お客様注番。記号・空白を省き、シンクスの上限 14桁(全角は2桁)に入れる。
    長い時は末尾を残す(2026-12-23 実データ552件: 頭を残すと18件が別の図番と同じになる。末尾なら0件)"""
    t = "".join(c for c in unicodedata.normalize("NFKC", str(drawing_no or "")) if unicodedata.category(c)[0] in "LN" and _sjis(c))
    while _width(t) > 14:
        t = t[1:]
    return t


def order_to(category) -> str:
    """分類 → 仕向先注番。上限 30桁(全角は2桁)。シンクスが断る ` と、画面の仕組みで断られる < > & " '、文字化けする字は省く"""
    t = "".join(c for c in unicodedata.normalize("NFKC", str(category or "")) if c not in "`<>&\"'" and c.isprintable() and _sjis(c)).strip()
    while _width(t) > 30:
        t = t[:-1]
    return t.strip()


def quote(proc: str, proc_name: str, mat: str, size: list, qty: int, delivery: str, faces: str = "", mz: str = "", mc: str = "", notes=("", "")) -> dict:
    """1行の見積。faces = 加工箇所 T1T2W1W2L1L2(「100000」の形。1F・2F などの時だけ)、mz・mc = 全周・4コーナーのメントリ(画面に出る文字)。notes = (お客様注番, 仕向先注番)。proc = K(4F)/P(6F)/D(アルミ丸棒切断)、mat = 簡易入力コード、size = [T, W, L] か [径, L]。
    取れない時は kind: input(条件の問題) / setting(納品先) / login / net / page(画面の作り)"""
    with _lock:
        for again in (False, True):
            try:
                return _quote(_session(), proc, proc_name, mat, [float(x) for x in size], int(qty), delivery, faces, mz, mc, notes)
            except SessionLost:
                reset_session()                                      # ログインが切れていた → 1回だけやり直す
                if again:
                    return _ng("login", "シンクスにログインし直しても続けられませんでした")
            except LoginError as ex:
                reset_session()
                return _ng("login", f"{ex}。サーバーPCの 常駐モニター →「連携アカウント」で確かめてください")
            except PageError as ex:
                return _ng("page", f"シンクスの画面が変わったようです(アプリの修正が必要): {ex}")
            except urllib.error.HTTPError as ex:
                reset_session()
                return _ng("page" if ex.code < 500 else "net", f"シンクスがエラー {ex.code} を返しました")
            except OSError as ex:
                reset_session()
                return _ng("net", f"シンクスに接続できませんでした({type(ex).__name__})")
    return _ng("page", "?")


def _row(op, v: dict, body_delivery: tuple, i: int, proc, proc_name, mat, size, qty, faces="", mz="", mc="", notes=("", "")) -> tuple:
    """見積の1行(Meisai[i])に入れる値 → (値, その行の情報)。頼めない時は (None, 理由)"""
    f2 = lambda x: f"{x:.2f}"   # noqa: E731
    zai = _zai(op, proc, mat)
    if not zai:
        return None, _ng("input", f"{proc_name} では、この材質(コード {mat})を選べません")
    zc, zn = str(zai["Value"]).strip(), str(zai["Text"]).strip()
    t = f2(size[0])
    if proc in "KM":                                                 # 4F・円形は在庫の板厚だけ
        ts = [str(x.get("Snp1") or "").strip() for x in _list(op, f"api/W002000/Snp1List/{urllib.parse.quote(zc)}")]
        if proc == "M":                                              # 円形は、必要な厚さ以上で一番近い在庫
            up = sorted(float(x) for x in ts if re.fullmatch(r"\d+(\.\d+)?", x) and float(x) >= size[0] - 1e-9)
            size, t = [(up or size)[0], size[1]], f2((up or size)[0])
        if t not in ts and f"{size[0]:g}" not in ts:
            return None, _ng("input", f"{zn} に板厚 {size[0]:g} の在庫がありません")
    faces = faces if proc in PICK_FACES and re.fullmatch(r"[01]{6}", faces or "") else FACES.get(proc, "000000")
    if proc in PICK_FACES and faces == "000000":
        return None, _ng("input", "加工箇所(削る面)を選んでください")
    s1, s2, s3 = (t, f2(size[1]), f2(size[2])) if len(size) == 3 else (t, f2(size[1]), "") if proc == "M" else (t, "", f2(size[1]))
    r = _json(op, "api/W002000/GetShohin", {"TokuiCode": v.get("CustomerCode", ""), "NohinCode": body_delivery[0], "KakouCode": proc, "KoshuCode": zc, "Snp1": s1, "Snp2": s2 or "0", "Snp3": s3 or "0",
                                            **dict(zip(("T1", "T2", "W1", "W2", "L1", "L2"), faces))})
    if not isinstance(r, dict) or not r.get("Status"):
        e = " ".join(str(x) for x in ((r or {}).get("ErrorMessage1"), (r or {}).get("ErrorMessage2")) if x)
        return None, _ng("input", re.sub(r"\s+", " ", e) or "この寸法・材質の商品がシンクスにありません")
    ment = {k: [(str(x.get("Value") or ""), str(x.get("Text") or "").strip()) for x in r.get(k) or []] for k in ("ZMentori", "CMentori")}
    mcode = {}
    for k, want in (("ZMentori", mz), ("CMentori", mc)):
        mcode[k] = next((c for c, t0 in ment[k] if t0 == want), "") if want else ""
        if want and not mcode[k]:
            return None, _ng("input", f"{'全周' if k[0] == 'Z' else '4コーナー'}メントリ「{want}」は、この条件では選べません。選べる物: " + "・".join(t0 for _, t0 in ment[k][:12]))
    m, g = f"Meisai[{i}].", lambda k: str(r.get(k) or "").strip()
    put = {m + "MS_KakouName": proc_name, m + "MS_KakouCode": proc, m + "MS_oKakouName": proc_name, m + "MS_oKakouCode": proc,
           m + "MS_ZaishitsuName": zn, m + "MS_ZaishitsuCode": zc, m + "MS_oZaishitsuName": zn, m + "MS_oZaishitsuCode": zc,
           m + "MS_SNP1": s1, m + "MS_SNP2": s2, m + "MS_SNP3": s3, m + "MS_SU": str(qty),
           m + "MS_ShohinCode": str((r.get("M003SHOHIN") or {}).get("HANM003001") or ""), m + "MS_SCenter": g("SCenter"), m + "MS_BinCode": g("BCode"), m + "MS_HaiJun": g("HJun"),
           m + "MS_HS1": g("HS1"), m + "MS_HS2": g("HS2"), m + "MS_HS3": g("HS3"), m + "MS_HM": g("HM"),
           m + "OptionEntry.HyojunSeido_T": g("HS1"), m + "OptionEntry.HyojunSeido_W": g("HS2"), m + "OptionEntry.HyojunSeido_L": g("HS3"), m + "OptionEntry.Heimendo": g("HM")}
    if mz or mc:
        put.update({m + "MS_ZMentoriName": mz, m + "MS_ZMentoriCode": mcode["ZMentori"], m + "MS_CMentoriName": mc, m + "MS_CMentoriCode": mcode["CMentori"]})
    put.update({m + k: x for k, x in zip(("MS_COrder", "MS_SOrder"), notes) if x})
    put.update({m + "MS_" + k: ("1" if x == "1" else "") for k, x in zip(("T1", "T2", "W1", "W2", "L1", "L2"), faces)})
    dims = "x".join(f"{x:g}" for x in size)
    return put, {"qty": qty, "name": zn, "spec": f"{unicodedata.normalize('NFKC', proc_name)} {unicodedata.normalize('NFKC', zn)} {dims}",
                 "cond": {"proc": proc, "faces": faces, "mat": mat, "size": size, "qty": qty, "delivery": body_delivery[1], "mz": mz, "mc": mc},
                 "ment": {"z": [x for _, x in ment["ZMentori"]], "c": [x for _, x in ment["CMentori"]]}, "notes": list(notes), "logged_in": True}


def _open_page(op, delivery: str) -> tuple:
    """見積の画面 → (アドレス, フォーム, 納品先)。納品先が無い時は (None, 理由, None)"""
    url, body = _req(op, f"{_base()}/{PAGE}")
    if not _logged_in(url, body):
        raise SessionLost
    fm = next((x for x in (_form("<form" + p) for p in re.split(r"(?i)<form", body)[1:]) if "NohinsakiCode" in {k for k, _ in x.fields}), None)
    if fm is None or not {"ACTNO", "Meisai[0].MS_SNP1", "Meisai[0].MS_KakouCode"} <= {k for k, _ in fm.fields}:
        raise PageError("見積の入力欄が見つかりません")
    d = _pick_delivery(deliveries(body), delivery)
    if not d:
        return None, _ng("setting", f"納品先「{delivery}」がシンクスの候補にありません。設定 → シンクス の納品先名を直してください"), None
    return url, fm, d


def _post(op, url: str, fm, put: dict, keep: str) -> str:
    """見積実行(明細登録)。注文は使わない"""
    names = {k for k, _ in fm.fields}
    miss = [k for k in put if k not in names and k != "OptionCopy"]
    if miss:
        raise PageError("入力欄がありません: " + "・".join(miss[:4]))
    data, seen = [], set()
    for k, old in fm.fields:                                         # 同じ名前の欄(行番号など)は画面の順のまま送る
        data.append((k, put.get(k, old)))
        seen.add(k)
    if "OptionCopy" not in seen:
        data.append(("OptionCopy", "xoff"))
    url2, res = _req(op, urllib.parse.urljoin(url, fm.action), data=data, headers={"Referer": url}, timeout=60)
    if not _logged_in(url2, res):
        raise SessionLost
    try:
        (CACHE / "shinx_page").mkdir(parents=True, exist_ok=True)
        (CACHE / "shinx_page" / keep).write_text(_hide(res), encoding="utf-8")     # 最後の1枚だけ(作りが変わった時に調べるため)
    except OSError:
        pass
    return res


def _head(d: tuple) -> dict:
    return {"ACTNO": "ADV", "NohinsakiName": d[1], "NohinsakiCode": d[0], "OptionCopy": "xoff"}


def _quote(op, proc, proc_name, mat, size, qty, delivery, faces="", mz="", mc="", notes=("", "")) -> dict:
    url, fm, d = _open_page(op, delivery)
    if url is None:
        return fm
    put, info = _row(op, dict(fm.fields), d, 0, proc, proc_name, mat, size, qty, faces, mz, mc, notes)
    if put is None:
        return info
    res = _post(op, url, fm, {**_head(d), **put}, "result.html")
    o = _result(res)
    if not o.get("unit_price"):
        e = _message(res)
        if e:
            return _ng("input", e)
        raise PageError("見積の結果に単価が見つかりません")
    return {"ok": True, **o, **info, "at": datetime.now().isoformat(timespec="seconds")}


# ---------------- 材料が2つ以上の図面: 1回の見積に何行も入れて、お見積No. を1つにする(2026-12-24 ユーザー指示) ----------------
def quote_many(lines: list, delivery: str, notes=("", "")) -> dict:
    """lines = [{"tries": [(加工コード, 加工名, 材質, 寸法), ...], "qty"}]。行ごとに、tries の頼める物を1つ選んで1回で見積する。
    → {"ok": True, "results": [行ごとの結果], "web_no"} 。1回にまとめられない時は {"ok": False, "single": True}(呼んだ側が1行ずつ取る)"""
    with _lock:
        for again in (False, True):
            try:
                return _many(_session(), lines, delivery, notes)
            except SessionLost:
                reset_session()
                if again:
                    return _ng("login", "シンクスにログインし直しても続けられませんでした")
            except LoginError as ex:
                reset_session()
                return _ng("login", f"{ex}。サーバーPCの 常駐モニター →「連携アカウント」で確かめてください")
            except PageError as ex:
                return {**_ng("page", str(ex)), "single": True}
            except urllib.error.HTTPError as ex:
                reset_session()
                return {**_ng("page", f"エラー {ex.code}"), "single": True} if ex.code < 500 else _ng("net", f"シンクスがエラー {ex.code} を返しました")
            except OSError as ex:
                reset_session()
                return _ng("net", f"シンクスに接続できませんでした({type(ex).__name__})")
    return _ng("page", "?")


def _many(op, lines, delivery, notes) -> dict:
    from . import quote_no
    url, fm, d = _open_page(op, delivery)
    if url is None:
        return fm
    v, out, puts, k = dict(fm.fields), [], {}, 0
    for ln in lines:
        errs, info, put = [], None, None
        for proc, name, mat, size in ln["tries"]:                    # 4F → 6F のように、頼める加工を先に確かめる
            put, info = _row(op, v, d, k, proc, name, mat, [float(x) for x in size], int(ln["qty"]), notes=notes)
            if put is not None:
                break
            errs.append(f"{name}: {info.get('error')}")
        if put is None:
            out.append(_ng("input", " / ".join(errs) or "加工方法が決まっていません"))
            continue
        out.append({**info, "row": k})
        puts.update(put)
        k += 1
    if k < 2:
        return {**_ng("input", "まとめる行が2つありません"), "single": True, "results": out}
    for i in range(1, k):                                            # 画面の「行追加」と同じ
        _, h = _req(op, f"{_base()}/{PAGE}/NewRow/{i}", headers={"X-Requested-With": "XMLHttpRequest", "Referer": url})
        nf = _form("<form>" + h + "</form>")
        if f"Meisai[{i}].MS_SNP1" not in {n for n, _ in nf.fields}:
            raise PageError("行追加の形がいつもと違います")
        fm.fields += nf.fields
    today = f"{datetime.now():%Y/%m/%d}"
    before = {x["no"] for x in quote_no.shinx_rows(quote_no.shinx_history(op, today, today, Order_Sort="降順"))}
    res = _post(op, url, fm, {**_head(d), **puts}, "result_many.html")
    rows = [x for x in quote_no.shinx_rows(quote_no.shinx_history(op, today, today, Order_Sort="降順")) if x["no"] not in before]
    hit = _same_quote([x for x in out if "row" in x], rows, quote_no)       # 値段・納期・番号は、履歴に残った行から読む
    if not hit:
        e = _message(res)
        raise PageError("まとめた見積が履歴に見つかりません" + (f": {e}" if e else ""))
    at = datetime.now().isoformat(timespec="seconds")
    for x in out:
        if "row" in x:
            h = hit[x.pop("row")]
            x.update(ok=True, unit_price=round(h["price"]), total=round(h["total"] or h["price"] * x["qty"]), delivery=h["delivery"], center=h["center"], web_no=h["no"], at=at)
    return {"ok": True, "results": out, "web_no": next(iter(hit.values()))["no"]}


def _same_quote(want: list, rows: list, qn) -> dict:
    """全部の行が入っている1つのお見積No. → {行の番号: 履歴の行}"""
    by: dict = {}
    for x in rows:
        by.setdefault(x["no"], []).append(x)
    for no in sorted(by, reverse=True):
        left, hit = list(by[no]), {}
        for w in want:
            h = next((x for x in left if x["price"] and x["name"] == qn._n(w["name"]) and x["size"] == qn._size(w["cond"]["size"]) and x["qty"] == float(w["qty"])), None)
            if h is None:
                break
            left.remove(h)
            hit[w["row"]] = h
        if len(hit) == len(want):
            return hit
    return {}


def _int(x) -> int:
    try:
        return int(str(x).strip())
    except ValueError:
        return -1


# ---------------- 画面の写し(作りを調べる・画面が変わった時に直すため) ----------------
def _hide(body: str) -> str:
    """画面の合い言葉(トークン)は残さない"""
    return re.sub(r'(?i)(<input[^>]*RequestVerificationToken[^>]*value=")[^"]*', r"\1(伏せ字)", body)


def capture() -> dict:
    """見積の画面と、その画面が使う部品(スクリプト)・選択肢を .cache/shinx_page に置く。見積も注文もしない(見るだけ)"""
    out = CACHE / "shinx_page"
    out.mkdir(parents=True, exist_ok=True)
    got = []
    with _lock:
        op = _session()
        seen = set()
        for name in ("W002000_zaikomitsumori", "W004000_mitsumoririreki"):
            url, body = _req(op, f"{_base()}/{name}")
            if not _logged_in(url, body):
                reset_session()
                raise LoginError("シンクスのログインが切れています")
            (out / f"{name}.html").write_text(_hide(body), encoding="utf-8")
            got.append(name)
            for src in re.findall(r'(?i)<script[^>]+src="([^"]+)"', body):
                u = urllib.parse.urljoin(url, src)
                stem = re.sub(r"[^A-Za-z0-9_]+", "_", urllib.parse.urlsplit(u).path.split("/SHINXWEB/")[-1]).strip("_")
                if stem in seen or not u.startswith(_base()) or re.search(r"modernizr|jquery$|jqueryval", stem):
                    continue
                seen.add(stem)
                try:
                    (out / f"{stem}.js").write_text(_req(op, u, headers={"Referer": url})[1], encoding="utf-8")
                    got.append(stem)
                except urllib.error.HTTPError:
                    pass
    (out / "at.txt").write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    return {"ok": True, "got": got}


def _capture_quiet() -> None:
    try:
        r = capture()
        print(f"シンクスの画面の写しを取りました({len(r['got'])}件)")
    except Exception as ex:  # noqa: BLE001
        print(f"シンクスの画面の写しが取れませんでした: {type(ex).__name__}: {str(ex)[:120]}")
