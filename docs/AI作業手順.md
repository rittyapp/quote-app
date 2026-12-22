# AI作業手順 — 未知の図面を読んで見積JSONを作る(次のAIへ)

> 2026-10-22 追加(ユーザー指示): **読む前に図面の向きを直す**(図枠・表題欄・寸法の文字が読める向きに回してから読む。回した角度は `source.rotation` に記録。元PDFは回さない)。同じ会社・同じ書式の図面は同じように読む。


このフォルダの仕事は「図面PDF → 事実のJSON → ルールで価格 → 人がチェック → 見積書Excel」。
**あなた(AI)の担当は「事実のJSON」を正しく作ること。価格はコードが決める。** 価格を見て事実を曲げない。

```
【1】見積もり前 ──(python run.py ingest)──▶ 【2】見積もり中/<PDF名>/<PDF名>_p001.{pdf,png,json}
                                               │  ★AI: png を見て json の事実欄を埋める
                                               ▼
                                      python run.py check  → 決まりに沿っているか検査
                                      python run.py price  → 価格を計算(estimate)
                                               ▼
                    人: python app.py(見積アプリ)で一覧・補正値・チェック → 見積書Excel(【4】見積もり)
                                               ▼
                                      【3】見積もり済み(見積書にした図面のフォルダ)
```

---

## 手順(1ページずつ)

### 0. 準備(最初に1回)
1. `docs/JSON項目定義.md` を読む(項目の意味と数え方)
2. `examples/README.md` を読み、`examples/index.json` で似た図面を探せるようにしておく
3. `pip install -r requirements.txt`

### 1. 取り込み
```
python run.py ingest     # 【1】の PDF を【2】へ移動・ページ分割・PNG・JSONひな形
python run.py todo       # これから読むページの一覧
```

### 2. 1ページを読む(TODO のページごと)
1. `<id>.png` を見る(ベクターPDFなら `<id>.txt` に文字が出ているので併用。ラスターは画像を読むしかない)。小さい字は拡大して読む(PyMuPDF で clip 指定し 300dpi で切り出す)
2. **ページの種類**を決める(`page_kind`)。書類なら `document` に中身を書き写して `quote_target: false` で終わり
3. 図面なら、次の順に埋める(項目の決まりは `docs/JSON項目定義.md`)
   1. 表題欄: 客先・図番・品名・材質・処理・数量・尺度
   2. 注記: 表面処理・熱処理・一般公差・特記事項(クリーン・検査表・刻印)
   3. 外形: 3辺 or 径×長さ(小さい順)
   4. 特徴を数える: 穴(種類別)→ 段・ポケット・溝 → 公差・幾何公差 → 研削・仕上げ → 段取り数
   5. `process_main` と `precision_class`、`material.supply_code`(estimate_rules.yaml の supply_default)
4. **似た見本と比べる**: `examples/index.json` で 材質・加工種別・形 が近いものを開き、数え方・粒度をそろえる
5. `extraction.evidence` に根拠、不確かな点は `quality.review_reasons` に書く。`extraction.status="DONE"`, `by`, `at`
6. 同じPDFに見積書・注文書があれば、その図面の JSON に `actual` を入れる(校正用)

### 3. 検査と計算
```
python run.py check      # NG が出たら直す(コード値の誤り・必須項目の抜け)
python run.py price      # 価格を計算
python run.py list       # 一覧で、とんでもない値(桁違い)が無いか見る
```
桁違いの価格は、たいてい **寸法の読み違い(mm/尺度)か、個数の数え過ぎ** が原因。estimate の内訳(`estimate.machining.items`)で一番大きい項目を見る。

### 4. 人に渡す
`python app.py`(見積アプリ)を案内する。NEEDS_REVIEW の理由は一覧の右パネルに出る。

---

## やってはいけないこと
- 価格・時間・重量を JSON に直接書く(`estimate` は計算結果。手で直すなら `adjust.override_unit_price`)
- 価格を「それらしく」するために特徴の数を変える(補正は人が `config/corrections.yaml` か図面補正で行う)
- config に無いコード値を作る(必要なら config に追加を提案し、notes に書く)
- 【1】見積もり前 の元PDFを編集する(取り込みで `_original/` に移すだけ)
- `examples/` を書き換える(見本は固定。新しい見本を足すときは別名で追加し README に1行)

## ルールや単価を変えたいとき
- 単価・時間・取り代・外注費・販売係数 → `config/estimate_rules.yaml`(`rule_version` を上げ、`docs/見積ルール.md` の変更履歴に1行)
- 材料単価 → `config/materials.yaml`、仕入区分の係数 → `config/supply_forms.yaml`、小口係数 → `config/material_pricing.yaml`
- 変えたら `python run.py price` → `python tools/check_calibration.py`(実績との差 MAPE を確認)→ `python -m pytest -q tests`

## 新しい種類の図面が来たら(将来の拡張)
| 状況 | すること |
|---|---|
| 新しい材質 | `materials.yaml` に比重・基準単価(問屋レベル)・source・aliases、`estimate_rules.yaml material_factor` に削りにくさ |
| 新しい表面処理・熱処理 | `processes.yaml` にコードと aliases、`estimate_rules.yaml outsourcing` に単価・最低料金 |
| 新しい加工の特徴 | `estimate_rules.yaml time.per_part` に単位時間、`src/quote/estimate.py PART_FEATURES` に1行、`docs/JSON項目定義.md` に数え方、`src/quote/validate.py INT_FEATURES` に追加、テスト |
| 板金・溶接・製缶 | 現状は対象外(`quote_target:false`, skip_reason)。対応するなら ROADMAP に計画を書いてから |
| 実績価格が手に入った | 図面JSONに `actual` → `python tools/check_calibration.py` → 提案を人に見せる(config は自動で変えない) |
