"""見積アプリを動かすのに必要な Python と部品(ライブラリ)がそろっているか調べる。

    python tools/check_env.py            … 調べて結果を表示(必須が足りなければ終了コード1)
    python tools/check_env.py --install  … 足りない部品を pip で入れる(ユーザー領域)
    python tools/check_env.py --json     … 初期設定(setup_gui.ps1)用に JSON で返す

自動見積もりアプリサーバー初期設定.bat(セットアップ\\setup_gui.ps1)から呼ばれる。2026-12-19: OCR・トレイの部品も見るように
"""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

NEED_PY = (3, 9)
REQ = Path(__file__).resolve().parents[1] / "requirements.txt"
# (import名, pip名, 何に使うか, 必須か)
PACKAGES = [
    ("yaml", "pyyaml>=6", "設定ファイル(config)を読む", True),
    ("pydantic", "pydantic>=2.5", "図面データの形のチェック", True),
    ("openpyxl", "openpyxl>=3.1", "Excel の読み書き", True),
    ("fitz", "pymupdf>=1.23", "PDFのページ分割・画像化・サムネイル", True),
    ("PIL", "pillow>=9", "画像", True),
    ("pystray", "pystray>=0.19", "タスクトレイに常駐", True),
    ("nacl", "pynacl>=1.5", "ほかの PC から入れたパスワードの暗号化(常駐モニター)", False),
    ("numpy", "numpy", "OCR の計算", False),
    ("cv2", "opencv-python-headless", "下読み(表題欄の枠)・画像処理", False),
    ("rapidocr_onnxruntime", "rapidocr_onnxruntime", "下読み(図番・材質のOCR)", False),
    ("rapidocr", "rapidocr>=3", "仕入れ見積もりのOCR", False),
    ("onnxruntime", "onnxruntime", "OCR の実行", False),
    ("pytest", "pytest>=8", "テスト(開発用。アプリには不要)", False),
]


def _try_import(mod: str) -> tuple:
    """部品を別のプロセスで読み込んでみる(読み込むと Python ごと落ちる部品があっても、確認は最後まで続ける。2026-12-19)"""
    code = ("import importlib,sys\n"
            f"m=importlib.import_module({mod!r})\n"
            "print(getattr(m,'__version__','') or '')")
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return False, "", "読み込みに 2 分以上かかりました", False
    out = (r.stdout or b"").decode("utf-8", "replace").strip()
    err = (r.stderr or b"").decode("utf-8", "replace").strip()
    if r.returncode == 0:
        return True, out.splitlines()[-1] if out else "", "", False
    rc = r.returncode & 0xFFFFFFFF
    crash = rc >= 0xC0000000 or r.returncode < 0
    if crash:
        return False, "", f"読み込むと Python が落ちます(終了コード 0x{rc:08X})", True
    last = err.splitlines()[-1] if err else f"終了コード {r.returncode}"
    return False, "", last[:200], False


def check() -> list[dict]:
    rows = []
    for mod, pip, what, must in PACKAGES:
        ok, ver, err, crash = _try_import(mod)
        rows.append({"pip": pip, "mod": mod, "what": what, "must": must, "ok": ok, "ver": ver, "err": err, "crash": crash})
    return rows


def main() -> int:
    ok_py = sys.version_info[:2] >= NEED_PY
    if "--json" in sys.argv:
        rows = check()
        print(json.dumps({"python": sys.version.split()[0], "exe": sys.executable, "ok_py": ok_py, "rows": rows,
                          "missing_must": [r["pip"] for r in rows if r["must"] and not r["ok"]],
                          "missing_opt": [r["pip"] for r in rows if not r["must"] and not r["ok"]],
                          "crash": [r["pip"] for r in rows if r.get("crash")]}, ensure_ascii=False))
        return 0 if ok_py and not any(r["must"] and not r["ok"] for r in rows) else 1
    install = "--install" in sys.argv
    print(f"Python {sys.version.split()[0]}  ({sys.executable})  … {'OK' if ok_py else 'NG: 3.9 以上が必要'}")
    if install:
        print("\n部品を入れます(requirements.txt)…")
        user = [] if "runtime" in Path(sys.executable).parts else ["--user"]     # 持ち運び版の Python には直接入れる
        r = subprocess.call([sys.executable, "-m", "pip", "install", *user, "--disable-pip-version-check", "-r", str(REQ)])
        if r != 0:
            print("[!] pip でのインストールに失敗しました。ネットワーク(社内プロキシ)を確認してください")
        importlib.invalidate_caches()
    rows = check()
    for r in rows:
        mark = "OK " if r["ok"] else ("不足" if r["must"] else "なし(任意)")
        print(f"  [{mark}] {r['pip']:<24} {r['what']} {r['ver']}")
    if not ok_py or any(r["must"] and not r["ok"] for r in rows):
        return 1
    print("\n見積アプリを動かす準備はできています。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
