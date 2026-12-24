"""OCR の部品が、古い Visual C++ の部品(msvcp140.dll)のせいで強制終了する PC を直す(2026-12-24 ユーザー指示: アプリの側で直す)

1) private(): 新しい部品を見積アプリ用のフォルダ(サーバーPCのディスク)に置き、OCR の子プログラムだけがそれを使う。管理者の許可は要らず、Windows は変えない
2) official(): それでもだめな時。人が「直す」を押したら、Microsoft の配布元から正式な部品を取って入れる(Windows の許可の窓が出る)
どちらも、Microsoft の電子署名を確かめた物だけを使う。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

WIN = sys.platform == "win32"
URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"        # Microsoft の「いつも最新版」のアドレス
NAMES = re.compile(r"^(msvcp140(_\w+)?|concrt140|vcruntime140(_\w+)?)\.dll$", re.I)
_KEEP: list = []


def folder() -> Path:
    from . import local_cache as lc
    return lc.root() / f"vc_py{sys.version_info[0]}{sys.version_info[1]}"


def preload() -> bool:
    """子プログラムの始め(ほかの部品を読む前)に呼ぶ: 用意した新しい部品を先に読んでおくと、後から来る OCR の部品もそれを使う"""
    d = folder()
    if not WIN or not (d / "use.txt").exists():
        return False
    import ctypes
    _KEEP.append(os.add_dll_directory(str(d)))
    for n in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll", "concrt140.dll"):
        if (d / n).exists():
            try:
                _KEEP.append(ctypes.WinDLL(str(d / n)))
            except OSError:
                pass
    return True


def _ps(script: str, timeout: int, **env) -> subprocess.CompletedProcess:
    kw = {"creationflags": 0x08000000} if WIN else {}
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], capture_output=True, timeout=timeout,
                          stdin=subprocess.DEVNULL, env={**os.environ, **env}, **kw)


def signed(files: list) -> bool:
    """全部に Microsoft の正しい電子署名があるか"""
    ps = ("$ok=$true; foreach($f in $env:AQ_FILES -split '\\|'){ $s=Get-AuthenticodeSignature -LiteralPath $f; "
          "if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation'){ $ok=$false } }; if($ok){'SIGNED'}else{'NO'}")
    try:
        r = _ps(ps, 120, AQ_FILES="|".join(map(str, files)))
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(files) and r.stdout.decode("ascii", "replace").strip() == "SIGNED"


def pick(whl: Path, dest: Path) -> list:
    """配布物から、要る DLL だけを取り出す"""
    out: dict = {}
    with zipfile.ZipFile(whl) as z:
        for n in z.namelist():
            b = n.rsplit("/", 1)[-1]
            if NAMES.match(b) and b.lower() not in out:
                (dest / b.lower()).write_bytes(z.read(n))
                out[b.lower()] = dest / b.lower()
    return list(out.values())


def private() -> str:
    """部品を用意する。できたら空、できなければ理由"""
    d = folder()
    try:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            kw = {"creationflags": 0x08000000} if WIN else {}
            r = subprocess.run([sys.executable, "-m", "pip", "download", "msvc-runtime", "--no-deps", "--only-binary=:all:", "--disable-pip-version-check", "-q", "-d", str(t)],
                               capture_output=True, timeout=300, stdin=subprocess.DEVNULL, **kw)
            w = next(iter(t.glob("*.whl")), None)
            if r.returncode or not w:
                return "部品をインターネットから取れませんでした(通信を確認)"
            (t / "x").mkdir()
            got = pick(w, t / "x")
            if not any(p.name == "msvcp140.dll" for p in got):
                return "部品の中身がいつもと違います"
            if not signed(got):
                return "Microsoft の署名を確かめられなかったので、使いませんでした"
            d.mkdir(parents=True, exist_ok=True)
            for p in got:
                (d / p.name).write_bytes(p.read_bytes())
            (d / "use.txt").write_text(w.name, encoding="utf-8")
        return ""
    except (OSError, subprocess.SubprocessError, zipfile.BadZipFile) as ex:
        return f"{type(ex).__name__}: {str(ex)[:100]}"


def drop() -> None:
    """用意した部品を使うのをやめる(効かなかった時)"""
    try:
        (folder() / "use.txt").unlink()
    except OSError:
        pass


def official() -> dict:
    """Microsoft の正式な部品を入れる(人が「直す」を押した時だけ)。サーバーPCの画面に Windows の許可の窓が出る"""
    if not WIN:
        return {"ok": False, "message": "Windows のサーバーPCでだけ使えます"}
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "vc_redist.x64.exe"
        try:
            with urllib.request.urlopen(URL, timeout=120) as r:
                f.write_bytes(r.read())
        except OSError as ex:
            return {"ok": False, "message": f"Microsoft の配布元からダウンロードできませんでした(通信を確認): {type(ex).__name__}"}
        if not signed([f]):
            return {"ok": False, "message": "ダウンロードした物に Microsoft の署名を確かめられなかったので、実行しませんでした"}
        try:
            r = _ps("try{ $p=Start-Process -FilePath $env:AQ_F -ArgumentList '/install','/passive','/norestart' -Verb RunAs -Wait -PassThru -ErrorAction Stop; 'CODE '+$p.ExitCode }catch{ 'DENIED' }", 900, AQ_F=str(f))
        except (OSError, subprocess.SubprocessError):
            return {"ok": False, "message": "時間内に終わりませんでした。サーバーPCの画面に、許可を待っている窓が無いか見てください"}
        m = re.search(r"CODE (-?\d+)", r.stdout.decode("ascii", "replace"))
        if not m:
            return {"ok": False, "message": "サーバーPCの画面の許可の窓で「はい」が押されなかったので、入れていません"}
        c = int(m[1])
        if c in (0, 1638):                                    # 1638 = もう同じか新しい版が入っている
            return {"ok": True, "message": "部品を入れました" if c == 0 else "新しい部品はもう入っています"}
        if c in (3010, 1641):
            return {"ok": True, "reboot": True, "message": "部品を入れました。サーバーPC(Windows)を再起動すると使えるようになります"}
        return {"ok": False, "message": f"部品を入れられませんでした(番号 {c})"}
