"""LAN の見積サーバー探しと、ほかの PC からつながらない時の確認・自動設定(2026-12-20 ユーザー指示)

- 探す: 見積アプリは UDP 8765 で「auto-quote?」に答える。探す側は LAN に一斉に聞いて、1秒以内の答えを集める
  (NAS を共有している時は server.json の分も足す)。見積一覧・常駐モニターに出し、クリックでそのサーバーへ
- 確かめる(サーバーPC): ファイアウォールの許可 / ネットワークの種類(パブリックだと許可が効かない) / スリープ / LAN で公開しているか
- 直す(常駐モニターで内容を見せて、押した時だけ): ファイアウォールの許可・ネットワークをプライベートに(管理者の確認が出る)、スリープしない
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from typing import Optional

DISC_PORT = 8765
ASK = b"auto-quote?"
PORTS = "8765-8769"
FW_TCP = "見積アプリ(TCP 8765-8769)"           # 初期設定と同じ名前
FW_UDP = "見積アプリ(UDP 8765 サーバー探し)"
_INFO: dict = {}
_CACHE = {"at": 0.0, "val": []}
_NO_WIN = 0x08000000 if sys.platform == "win32" else 0


# ───────── 探す ─────────
def start_responder(info: dict) -> None:
    """ほかの PC の「auto-quote?」に、この見積アプリのアドレスを答える"""
    _INFO.update(info)

    def run():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("0.0.0.0", DISC_PORT))
        except OSError as ex:
            print(f"LAN のサーバー探しに答える準備ができませんでした(UDP {DISC_PORT} が使えません。ほかの PC の一覧に出ないだけで、見積アプリは動きます): {ex}")
            return
        while True:
            try:
                data, addr = s.recvfrom(256)
                if data.startswith(ASK):
                    s.sendto(json.dumps({"app": "auto-quote", **_INFO}, ensure_ascii=False).encode("utf-8"), addr)
            except OSError:
                time.sleep(1)

    threading.Thread(target=run, daemon=True).start()


def _broadcasts() -> list[str]:
    from .server_info import lan_ips
    out = ["255.255.255.255"]
    for ip in lan_ips():
        p = ip.split(".")
        if len(p) == 4:
            out.append(".".join(p[:3] + ["255"]))     # /24 の一斉(多くの社内LAN)
    return list(dict.fromkeys(out))


_PEER: dict = {}          # ip -> (見積サーバーか, 期限)


def is_server(ip: str) -> bool:
    """その IP の PC で見積サーバーが動いているか(LAN の一覧か、直接聞いて確かめる)。結果は少しの間おぼえる"""
    c = _PEER.get(ip)
    if c and c[1] > time.time():
        return c[0]
    ok = any(d.get("ip") == ip for d in _CACHE["val"])
    lo, hi = (int(x) for x in PORTS.split("-"))
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for port in range(lo, hi + 1):
        if ok:
            break
        try:
            with op.open(f"http://{ip}:{port}/api/ping", timeout=1) as r:
                ok = json.loads(r.read(4096).decode("utf-8")).get("app") == "auto-quote"
        except (OSError, ValueError, AttributeError):
            if port == lo and _refused(ip) is None:        # 返事が無い(ファイアウォール)なら、ほかの番号も待たない
                break
    if len(_PEER) > 300:
        _PEER.clear()
    _PEER[ip] = (ok, time.time() + (600 if ok else 30))
    return ok


def _refused(ip: str):
    """8765 が閉じているだけ(すぐ断られる)なら True、返事が無ければ None"""
    try:
        socket.create_connection((ip, DISC_PORT), timeout=0.5).close()
        return True
    except ConnectionRefusedError:
        return True
    except OSError:
        return None


def discover(wait: float = 1.2, force: bool = False) -> list[dict]:
    """LAN で動いている見積サーバー(自分も含む)。30秒は覚えておく"""
    if not force and time.time() - _CACHE["at"] < 30:
        return _CACHE["val"]
    found: dict = {}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.2)
        for b in _broadcasts():
            try:
                s.sendto(ASK, (b, DISC_PORT))
            except OSError:
                pass
        end = time.time() + wait
        while time.time() < end:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                d = json.loads(data.decode("utf-8"))
            except ValueError:
                continue
            if d.get("app") == "auto-quote" and str(d.get("url") or "").startswith(("http://", "https://")):
                d["ip"] = addr[0]
                found[str(d.get("host") or addr[0]).lower()] = d
        s.close()
    except OSError:
        pass
    try:                                                 # NAS を共有している時の記録(server.json)も足す
        from .server_info import alive
        for v in alive() or []:
            h = str(v.get("host") or "").lower()
            if h and h not in found and v.get("lan"):
                urls = [u for u in (v.get("urls") or []) if "localhost" not in u]
                if urls:
                    found[h] = {"host": v.get("host"), "url": urls[-1], "ip": (v.get("ips") or [None])[0], "base": re.sub(r"[\\/][^\\/]+[\\/]?$", "", str(v.get("data") or "")) or None, "via": "server.json"}
    except Exception:  # noqa: BLE001
        pass
    me = str(_INFO.get("host") or "").lower()
    val = sorted(found.values(), key=lambda d: (str(d.get("host") or "").lower() != me, str(d.get("host") or "")))
    for d in val:
        d["self"] = str(d.get("host") or "").lower() == me
    _CACHE.update(at=time.time(), val=val)
    return val


# ───────── 確かめる(サーバーPC) ─────────
def _ps(cmd: str, timeout: int = 20) -> str:
    if sys.platform != "win32":
        return ""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + cmd],
                           capture_output=True, timeout=timeout, creationflags=_NO_WIN)
        return (r.stdout or b"").decode("utf-8", "replace").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def check(lan: bool, url: str) -> dict:
    items = []
    win = sys.platform == "win32"
    items.append({"key": "lan", "name": "ほかの PC に公開", "ok": bool(lan),
                  "detail": "LAN に公開しています" if lan else "この PC からだけ(config/server.yaml の share_on_lan が false)",
                  "fix": None, "how": "config/server.yaml の share_on_lan を true にして再起動"})
    if win:
        j = _ps("$r=@(); foreach($n in @('%s','%s')){ $x=Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue | Select-Object -First 1;"
                " $r += [pscustomobject]@{n=$n; on=[bool]($x -and $x.Enabled -eq 'True'); prof=if($x){[string]$x.Profile}else{''}} }; $r | ConvertTo-Json -Compress" % (FW_TCP, FW_UDP))
        try:
            fw = {d["n"]: d for d in (json.loads(j) if j.startswith("[") else [json.loads(j)])} if j else {}
        except ValueError:
            fw = {}
        tcp, udp = fw.get(FW_TCP, {}), fw.get(FW_UDP, {})
        items.append({"key": "firewall", "name": "ファイアウォールの許可", "ok": bool(tcp.get("on")) and bool(udp.get("on")),
                      "detail": ("見積アプリ(TCP %s)" % PORTS + ("✔" if tcp.get("on") else "✖") + " / サーバー探し(UDP %d)" % DISC_PORT + ("✔" if udp.get("on") else "✖")) if fw else "確かめられませんでした",
                      "fix": "firewall", "how": f"受信の許可を足す: TCP {PORTS}(見積アプリ)と UDP {DISC_PORT}(サーバー探し)。プライベート・ドメインのネットワークだけ。インターネットには公開しません。管理者の確認が出ます"})
        j = _ps("Get-NetConnectionProfile | Select-Object Name,InterfaceAlias,@{n='cat';e={[string]$_.NetworkCategory}} | ConvertTo-Json -Compress")
        try:
            prof = json.loads(j) if j else []
            prof = prof if isinstance(prof, list) else [prof]
        except ValueError:
            prof = []
        pub = [p for p in prof if p.get("cat") == "Public"]
        items.append({"key": "profile", "name": "ネットワークの種類", "ok": bool(prof) and not pub,
                      "detail": " / ".join(f"{p.get('InterfaceAlias')}: {'パブリック' if p.get('cat') == 'Public' else 'プライベート' if p.get('cat') == 'Private' else 'ドメイン'}" for p in prof) or "確かめられませんでした",
                      "fix": "private" if pub else None,
                      "how": "パブリック(公共の Wi-Fi 用)だとファイアウォールの許可が効きません。社内のネットワークをプライベートにします。管理者の確認が出ます"})
        out = _ps("powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE")
        vals = re.findall(r"0x[0-9a-fA-F]{8}", out)
        ac = int(vals[-2], 16) if len(vals) >= 2 else None    # 最後の2つが AC(電源につないだ時)・DC(バッテリー)
        items.append({"key": "sleep", "name": "スリープ(電源につないでいる時)", "ok": ac == 0,
                      "detail": ("しない" if ac == 0 else f"{ac // 60} 分でスリープ" if ac else "確かめられませんでした"),
                      "fix": "sleep" if ac else None,
                      "how": "スリープするとほかの PC から開けません。電源につないでいる時はスリープしないようにします(画面を消すのはそのまま)"})
    host = url.split("//")[-1].split(":")[0] if url else socket.gethostname()
    try:
        ip = socket.gethostbyname(host)
        ok = not ip.startswith("127.")
        items.append({"key": "name", "name": "PC の名前で引ける", "ok": ok, "detail": f"{host} → {ip}", "fix": None,
                      "how": "ほかの PC で開けない時は、そちらのコマンドプロンプトで ping " + host + " を試す。名前で届かない社内LANなら、config/server.yaml の public_host に IP アドレスを書く"})
    except OSError as ex:
        items.append({"key": "name", "name": "PC の名前で引ける", "ok": False, "detail": f"{host}: {ex}", "fix": None,
                      "how": "config/server.yaml の public_host に IP アドレスを書いて再起動"})
    return {"items": items, "url": url, "ok": all(i["ok"] for i in items)}


def fix(key: str) -> dict:
    """押した物だけ直す。管理者が要る物は Windows の確認(はい/いいえ)が出る"""
    if sys.platform != "win32":
        return {"ok": False, "message": "Windows だけで使えます"}
    if key == "sleep":
        r = subprocess.run(["powercfg", "/change", "standby-timeout-ac", "0"], capture_output=True, creationflags=_NO_WIN)
        return {"ok": r.returncode == 0, "message": "電源につないでいる時はスリープしないようにしました" if r.returncode == 0 else "変えられませんでした(会社の設定で止められている可能性があります)"}
    if key == "firewall":
        cmd = (f"Remove-NetFirewallRule -DisplayName '{FW_TCP}' -ErrorAction SilentlyContinue; "
               f"New-NetFirewallRule -DisplayName '{FW_TCP}' -Direction Inbound -Protocol TCP -LocalPort {PORTS} -Action Allow -Profile Private,Domain | Out-Null; "
               f"Remove-NetFirewallRule -DisplayName '{FW_UDP}' -ErrorAction SilentlyContinue; "
               f"New-NetFirewallRule -DisplayName '{FW_UDP}' -Direction Inbound -Protocol UDP -LocalPort {DISC_PORT} -Action Allow -Profile Private,Domain | Out-Null")
    elif key == "private":
        cmd = "Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq 'Public' } | Set-NetConnectionProfile -NetworkCategory Private"
    else:
        return {"ok": False, "message": "知らない操作です"}
    enc = base64.b64encode(cmd.encode("utf-16-le")).decode("ascii")
    outer = ("try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile -EncodedCommand %s'; 'ok' } catch { 'no' }" % enc)
    res = _ps(outer, timeout=180)
    if res.endswith("no"):
        return {"ok": False, "message": "Windows の確認で『いいえ』が押されたか、管理者の権限がありません(会社の管理者に頼んでください)"}
    return {"ok": True, "message": "設定しました。下の確認がすべて ✔ になったか見てください"}
