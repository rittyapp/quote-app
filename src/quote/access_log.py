"""だれが・いつ見積アプリにつないだか / 再解析に戻した記録(ユーザー指示 2026-10-28)

* 画面(コンソール)の文字に時刻を付ける(stamp_print)
* PC(IPアドレス → PC名)が初めてつないだ時・10分ぶりに戻った時に「接続」、10分操作が無ければ「切断」と出す
* 同じ内容を 【6】DATA/logs/access/YYYY-MM-DD.jsonl に1行ずつ残す(日ごとのファイル。2026-11-12 から。
  それより前の logs/access.jsonl はそのまま残してある)
* 再解析に戻した・状態を変えた等の操作も、だれ(PC名)がやったかを付けて出す
* 画面からの操作(POST)を「操作ログ」として残す(op。2026-11-12。常駐モニター /monitor で1週間分を見る)
* 日ごとのファイルは config/server.yaml の log_keep_days(既定7日)より古い物を消す(1日1回。ユーザー指示 2026-11-12「一週間くらい保持」)
"""
from __future__ import annotations

import builtins
import json
import socket
import threading
import time
from datetime import datetime, timedelta

from .paths import DATA

LOG_DIR = DATA / "logs" / "access"
KNOWN = DATA / "db" / "known_pcs.json"      # つないだ事のある PC の全期間の一覧(最後の時刻だけ。消さない。2026-12-21 ユーザー指示)
IDLE_SEC = 600
KEEP_DAYS = 7
_LOCK = threading.RLock()
_clients: dict = {}          # ip -> {"name", "first", "last"}
_names: dict = {}


_known: dict = {}
_known_loaded = [False]


def _kkey(ip: str, pc: str) -> str:
    return pc if pc and pc != ip else ip


def _known_load() -> dict:
    """初めて読む時にファイルが無ければ、残っている日ごとの記録(logs/access)から作る"""
    if _known_loaded[0]:
        return _known
    _known_loaded[0] = True
    try:
        _known.update(json.loads(KNOWN.read_text(encoding="utf-8")))
        return _known
    except FileNotFoundError:
        pass
    except Exception as ex:  # noqa: BLE001
        print(f"接続PCの一覧(db/known_pcs.json)が読めないので、残っている記録から作り直します: {ex}")
    files = sorted(LOG_DIR.glob("*.jsonl")) if LOG_DIR.exists() else []
    legacy = DATA / "logs" / "access.jsonl"
    for f in ([legacy] if legacy.exists() else []) + files:
        try:
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    e = json.loads(ln)
                except ValueError:
                    continue
                if e.get("ip") and e.get("at"):
                    _known_note(e["ip"], e.get("pc") or e["ip"], e["at"], e.get("event"), e.get("what") if e.get("event") in ("op", "action") else None)
        except OSError:
            pass
    _known_save()
    return _known


def _known_note(ip: str, pc: str, at: str, event=None, what=None) -> None:
    k = _kkey(ip, pc)
    r = _known.get(k)
    if r is None:
        r = _known[k] = {"pc": pc, "ip": ip, "first": at, "last": at, "connects": 0, "ops": 0}
        u = (_known.get(ip) or {}).get("user") if k != ip else ""        # IP で名前を付けた後に PC名が引けた時は、名前を引き継ぐ
        if u:
            r["user"] = u
    if at < (r.get("first") or at):
        r["first"] = at
    if at >= (r.get("last") or ""):
        r["last"], r["ip"] = at, ip
        if pc and pc != ip:
            r["pc"] = pc
    if event == "connect":
        r["connects"] = int(r.get("connects") or 0) + 1
    if what:
        r["ops"] = int(r.get("ops") or 0) + 1
        if at >= (r.get("last_op_at") or ""):
            r["last_op_at"], r["last_op"] = at, what


def _known_save() -> None:
    try:
        KNOWN.parent.mkdir(parents=True, exist_ok=True)
        tmp = KNOWN.with_suffix(".tmp")
        tmp.write_text(json.dumps(_known, ensure_ascii=False, indent=1), encoding="utf-8")
        import os
        os.replace(tmp, KNOWN)
    except OSError:
        pass


def set_user(key: str, user: str) -> list:
    """だれの PC か(人が自由に入れる名前。表示だけに使う。2026-12-22 ユーザー指示)"""
    with _LOCK:
        r = _known_load().get(key)
        if r is None:
            raise ValueError("この PC は一覧にありません")
        u = " ".join(str(user or "").split())[:30]
        if u:
            r["user"] = u
        else:
            r.pop("user", None)
        _known_save()
    return known()


def known() -> list:
    """つないだ事のある PC の全期間の一覧(常駐モニターの「接続PC」)"""
    with _LOCK:
        _known_load()
        return sorted(({"key": k, **v} for k, v in _known.items()), key=lambda r: r.get("last") or "", reverse=True)


def _ts() -> str:
    return datetime.now().strftime("%m/%d %H:%M:%S")


def stamp_print() -> None:
    """print の頭に時刻を付ける(1回だけ)"""
    if getattr(builtins.print, "_stamped", False):
        return
    orig = builtins.print

    def p(*a, **k):
        if a and k.get("file") is None:
            a = (f"[{_ts()}]",) + a
        orig(*a, **k)
    p._stamped = True
    builtins.print = p


def _write(row: dict) -> None:
    now = datetime.now()
    try:
        if row.get("ip"):
            with _LOCK:
                _known_load()
                ev = row.get("event")
                _known_note(row["ip"], row.get("pc") or row["ip"], row.get("last_at") or now.isoformat(timespec="seconds"), ev,
                            row.get("what") if ev in ("op", "action") else None)
                _known_save()
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with open(LOG_DIR / f"{now:%Y-%m-%d}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(dict(row, at=now.isoformat(timespec="seconds"), server=socket.gethostname()), ensure_ascii=False) + "\n")
    except OSError:
        pass


_pruned = {"day": None}


def prune(keep_days: int = 0) -> None:
    """日ごとのファイルを keep_days 日分だけ残す(見回りから呼ぶ。1日1回だけ動く)"""
    today = datetime.now().date()
    if _pruned["day"] == today:
        return
    _pruned["day"] = today
    if not keep_days:
        try:
            from .server_info import config
            keep_days = int(config().get("log_keep_days") or KEEP_DAYS)
        except Exception:  # noqa: BLE001
            keep_days = KEEP_DAYS
    for f in LOG_DIR.glob("????-??-??.jsonl") if LOG_DIR.exists() else []:
        try:
            if (today - datetime.strptime(f.stem, "%Y-%m-%d").date()).days >= keep_days:
                f.unlink()
        except (ValueError, OSError):
            pass
    try:
        from . import tray                      # ターミナルのログ(logs/console/日付.log)も同じ日数で
        tray.prune(keep_days)
    except Exception:  # noqa: BLE001
        pass


def read_days(days: int = 7) -> list:
    """接続・操作の記録を days 日分(新しい順)。常駐モニター用"""
    out = []
    today = datetime.now().date()
    for i in range(max(1, min(days, 31))):
        f = LOG_DIR / f"{today - timedelta(days=i):%Y-%m-%d}.jsonl"
        try:
            rows = f.read_text(encoding="utf-8", errors="replace").splitlines() if f.exists() else []
        except OSError:
            rows = []
        for ln in rows:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
    out.sort(key=lambda r: r.get("at") or "", reverse=True)
    return out


# 画面からの操作(POST)の名前。ここに無い物(画面の設定の保存・試算・状態の問い合わせ等)は残さない
OPS = {
    "/api/upload": "図面を取り込み(ファイルを送った)", "/api/ingest": "取り込みボタン", "/api/refresh": "一覧の更新",
    "/api/recalc": "再計算", "/api/record": "図面詳細で編集", "/api/list_edit": "一覧で編集", "/api/list_reset": "一覧の値を戻した",
    "/api/facts": "読み取り内容を訂正", "/api/material_pick": "材料を選んだ", "/api/material_fit": "材料の大きさを合わせた",
    "/api/dim_ok": "寸法確認の印を消した・戻した", "/api/material_source": "材料費の見積元を切り替え", "/api/purchase/fetch": "購入品の価格を取得", "/api/hakudo/quote": "白銅の見積を取得",
    "/api/hakudo/auto_resume": "白銅の自動見積を再開", "/api/pricing/save": "単価表を保存", "/api/corrections": "補正値を保存",
    "/api/actual": "実績を入力", "/api/actuals/export": "実績を書き出し", "/api/market/edit": "仕入れ実績を編集",
    "/api/techs/config": "テックスの設定を保存", "/api/techs/export": "テックス用に書き出し", "/api/techs/clear": "テックス入力済みを解除",
    "/api/open_original": "元のファイルを開いた", "/api/agent/restart": "解析AIを再起動", "/api/agent/stop": "解析AIを止めた", "/api/agent/models_check": "モデル一覧を確認",
    "/api/agent/run": "解析AIを開始", "/api/ai_adopt": "AIの値を採用", "/api/priority": "解析の優先順を変更", "/api/move_done": "見積もり済みへ移動",
}


def op(ip: str, path: str, body=None, code: int = 200, extra: str = "") -> None:
    """画面からの操作を1行残す(ターミナルには出さない。重くしないため PC名は引き済みの物か IP)"""
    what = OPS.get(path)
    if not what:
        return
    b = body if isinstance(body, dict) else {}
    ids = b.get("ids") if isinstance(b.get("ids"), list) else ([b["id"]] if b.get("id") else [])
    keys = [k for k in b.keys() if k not in ("id", "ids")][:6]
    detail = extra or ("・".join(keys) if keys else "")
    threading.Thread(target=lambda: _write({"event": "op", "what": what, "path": path, "ip": ip, "pc": name_of(ip),
                                            "ids": [str(x) for x in ids[:20]], "n": len(ids), "detail": detail[:120], "code": code}),
                     daemon=True).start()


def name_of(ip: str) -> str:
    """IP → PC名(分からなければIPのまま)。引くのは1回だけ"""
    if ip in _names:
        return _names[ip]
    if ip in ("127.0.0.1", "::1"):
        n = socket.gethostname() + "(このPC)"
    else:
        try:
            n = socket.gethostbyaddr(ip)[0].split(".")[0]
        except OSError:
            n = ip
    _names[ip] = n
    return n


def who(ip: str) -> str:
    n = name_of(ip)
    return n if n == ip else f"{n}({ip})"


def touch(ip: str, path: str = "") -> None:
    """リクエストのたびに呼ぶ。初めて・10分ぶりなら「接続」を出す"""
    now = time.time()
    with _LOCK:
        c = _clients.get(ip)
        new = c is None
        if new:
            _clients[ip] = c = {"first": now, "last": now}
        c["last"] = now
    if new:
        threading.Thread(target=_announce, args=(ip, path), daemon=True).start()   # PC名を引くのに時間がかかる事があるので別に


def _announce(ip, path):
    print(f"接続: {who(ip)}  つないだ数 {len(_clients)}台")
    _write({"event": "connect", "ip": ip, "pc": name_of(ip), "path": path})


def sweep_idle() -> None:
    """10分操作の無いPCを「切断」にする(見回りから呼ぶ)"""
    now = time.time()
    with _LOCK:
        gone = [ip for ip, c in _clients.items() if now - c["last"] > IDLE_SEC]
        rows = [(ip, _clients.pop(ip)) for ip in gone]
    for ip, c in rows:
        mins = int((c["last"] - c["first"]) / 60)
        print(f"切断(10分操作なし): {who(ip)}  使っていた時間 約{mins}分  残り {len(_clients)}台")
        _write({"event": "disconnect", "ip": ip, "pc": name_of(ip), "minutes": mins,
                "last_at": datetime.fromtimestamp(c["last"]).isoformat(timespec="seconds")})


def action(ip: str, what: str, ids=(), detail: str = "") -> None:
    """だれが何をしたか(再解析に戻した・状態を変えた等)"""
    ids = list(ids or [])
    head = ", ".join(ids[:5]) + (f" ほか{len(ids) - 5}件" if len(ids) > 5 else "")
    print(f"{what}: {head}  ← {who(ip)}" + (f"  「{detail[:60]}」" if detail else ""))
    _write({"event": "action", "what": what, "ip": ip, "pc": name_of(ip), "ids": ids, "detail": detail})


def current() -> list:
    with _LOCK:
        return [{"ip": ip, "pc": name_of(ip), "since": datetime.fromtimestamp(c["first"]).isoformat(timespec="seconds"),
                 "last": datetime.fromtimestamp(c["last"]).isoformat(timespec="seconds")} for ip, c in _clients.items()]
