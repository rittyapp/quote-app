"""見積アプリを動かすのに必要な Python と部品(ライブラリ)がそろっているか調べる。

    python tools/check_env.py            … 調べて結果を表示(足りなければ終了コード1)
    python tools/check_env.py --install  … 足りない部品を pip で入れる(ユーザー領域)

「Pythonの準備.bat」から呼ばれる。
"""
from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

NEED_PY = (3, 9)   # 3.9 で全テスト通過を確認(2026-10-22)
# (import名, pip名, 何に使うか, 必須か)
PACKAGES = [
    ("yaml", "pyyaml>=6", "設定ファイル(config)を読む", True),
    ("pydantic", "pydantic>=2.5", "図面データの形のチェック", True),
    ("openpyxl", "openpyxl>=3.1", "見積書Excelを作る", True),
    ("fitz", "pymupdf>=1.23", "PDFのページ分割・画像化・サムネイル", True),
    ("pytest", "pytest>=8", "テスト(開発・AI用。アプリには不要)", False),
]


def check() -> list[tuple]:
    rows = []
    for mod, pip, what, must in PACKAGES:
        try:
            m = importlib.import_module(mod)
            rows.append((pip, what, must, True, getattr(m, "__version__", getattr(m, "VersionBind", ""))))
        except Exception:  # noqa: BLE001
            rows.append((pip, what, must, False, ""))
    return rows


def main() -> int:
    install = "--install" in sys.argv
    ok_py = sys.version_info[:2] >= NEED_PY
    print(f"Python {sys.version.split()[0]}  ({sys.executable})  … {'OK' if ok_py else 'NG: 3.9 以上が必要'}")
    rows = check()
    missing = []
    for pip, what, must, ok, ver in rows:
        mark = "OK " if ok else ("不足" if must else "なし(任意)")
        print(f"  [{mark}] {pip:<16} {what} {ver}")
        if not ok:
            missing.append(pip)
    if install and missing:
        print("\n足りない部品を入れます: " + " ".join(missing))
        r = subprocess.call([sys.executable, "-m", "pip", "install", "--user", *missing])
        if r != 0:
            print("pip でのインストールに失敗しました(ネットワークや権限を確認してください)")
            return 1
        importlib.invalidate_caches()
        missing = [pip for pip, _, must, ok, _ in check() if not ok and must]
    need = [p for p, _, must, ok, _ in rows if must and not ok] if not install else missing
    if not ok_py or need:
        return 1
    print("\n見積アプリを動かす準備はできています。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
