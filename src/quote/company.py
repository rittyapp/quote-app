"""自社情報(見積書の自社欄・見積番号の頭2文字)。本物は db/company.yaml(GitHub に入れない・更新で上書きされない)。
config/company.yaml は書式の見本(# SAMPLE:)だけ。2026-12-21 ユーザー指示(GitHub に自社の住所・電話を載せない)。
前の版で config/company.yaml に本物を入れていた PC は、起動時に db/ へ写して config を見本に戻す"""
from __future__ import annotations

import yaml

from .paths import CONFIG, DATA

FILE = DATA / "db" / "company.yaml"
LEGACY = CONFIG / "company.yaml"
SAMPLE_MARK = "# SAMPLE:"
SAMPLE_TEXT = """# SAMPLE: これは書式の見本です。本物の自社情報は db/company.yaml に入ります(見積アプリの「見積書」タブ → 自社の情報)。配布元には入れません。
company_name: 株式会社サンプル 営業所
address: ○○県○○市○○町1-2-3
tel: "000-000-0000"
fax: "000-000-0000"
staff_code: XX          # 見積No.の頭2文字。担当ごとに変える
staff_name: ""
defaults:
  delivery: 打合せにより         # 受渡期日
  place: 貴社指定場所にて
  terms: 貴社お取引に準ずる
  validity: 1ヶ月
tax_note: (この価格には消費税は含まれておりません)
rows_per_sheet: 20
"""


def migrate() -> None:
    try:
        if FILE.exists() or not LEGACY.exists():
            return
        txt = LEGACY.read_text(encoding="utf-8")
        if txt.lstrip().startswith(SAMPLE_MARK):
            return
        FILE.parent.mkdir(parents=True, exist_ok=True)
        FILE.write_text(txt, encoding="utf-8")
        LEGACY.write_text(SAMPLE_TEXT, encoding="utf-8")
    except OSError:
        pass


migrate()


def path():
    return FILE if FILE.exists() else LEGACY


def load() -> dict:
    try:
        return yaml.safe_load(path().read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def update_text(updates: dict) -> None:
    """キーごとに1行ずつ書き換えて db/company.yaml に保存(コメントや他のキーはそのまま)"""
    import re
    src = path()
    txt = src.read_text(encoding="utf-8") if src.exists() else ""
    for k, v in updates.items():
        v = str(v or "").strip()
        line = f'{k}: "{v}"' if k in ("tel", "fax") else f"{k}: {v}"
        txt = re.sub(rf"(?m)^{k}:.*$", lambda m, l=line: l, txt) if re.search(rf"(?m)^{k}:", txt) else txt + f"\n{line}\n"
    yaml.safe_load(txt)
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(txt, encoding="utf-8")
