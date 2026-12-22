r"""フォルダの場所(1か所で定義)。フォルダ名を変えたらここだけ直す。

2026-10-22 フォルダ整理(ユーザー):
    自動見積もり作成\                ← BASE(ユーザーが置いた物だけ: 【1】〜【6】・ショートカット。AGENTS.md は 【6】DATA の中)
        【1】見積もり前\            図面PDFを入れる
        【2】見積もり中\            取り込み後のページ・JSON
        【3】見積もり済み\          見積書にした図面
        【4】提出用見積もり\        作った見積書Excel
        【5】仕入れ見積もり\        仕入先・材料屋の見積PDF(旧 サンプル図面（＠買値）)。読むだけ
        【6】DATA\                  ← DATA: プログラム・設定・DB・作ったデータは全部ここ
"""
from pathlib import Path

DATA = Path(__file__).resolve().parents[2]          # 【6】DATA
BASE = DATA.parent if DATA.name.startswith("【6】") else DATA   # 旧配置(DATAが一番上)でも動くように
ROOT = DATA                                          # 互換: これまで ROOT=プログラムのフォルダ

INBOX = BASE / "【1】見積もり前"
WORK = BASE / "【2】見積もり中"
DONE = BASE / "【3】見積もり済み"
OUT = BASE / "【4】提出用見積もり"
if (BASE / "【4】材料見積もり").exists():           # 2026-10-27: 【4】は材料見積もりに(見積書の機能はやめた)。名前を変えても動く
    OUT = BASE / "【4】材料見積もり"
ARCHIVE = BASE / "【7】archive"            # 2026-10-30: 使わなくなった解析済みを置く(一覧・計算の対象にしない)
TRASH = ARCHIVE / "_削除済み"             # SKIPの削除先(最後に消すのは人)
BUY = BASE / "【5】仕入れ見積もり"
if not BUY.exists() and (DATA / "サンプル図面（＠買値）").exists():   # 旧配置
    BUY = DATA / "サンプル図面（＠買値）"
if not OUT.exists() and (BASE / "【4】見積もり").exists():
    OUT = BASE / "【4】見積もり"

CONFIG = DATA / "config"
EXAMPLES = DATA / "examples"         # 次のAIのための見本(サンプル図面から作った正解JSON)
MARKET = DATA / "market"             # 買値データ(読み取り・入力AI)
DB = DATA / "db"                     # 材料屋DBなど
CACHE = DATA / ".cache"              # 画像の縮小版など(消してよい)
LOGS = DATA / "logs"

MATQ_PREP = OUT / "見積もり準備"       # 材料見積: 「材料見積」ボタンで作ったファイル
MATQ_DONE = OUT / "見積もり確定"       # 材料見積: 後の処理が終わった物(人が移す)
