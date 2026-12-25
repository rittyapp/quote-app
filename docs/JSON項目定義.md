# 図面JSON 項目定義(schema 0.3)— AI が図面を読んで埋める項目の決まり

1図面ページ = 1 JSON(`【2】見積もり中/<PDF名>/<PDF名>_pNNN.json`)。
**AI が書くのは「図面に書いてある事実」と「事実から決まる区分」だけ。** 価格・時間・重量は書かない(`python run.py price` が計算して `estimate` に入れる)。

見本: `examples/*.json`(サンプル図面34ページを目視で読んだ正解)と `examples/images/*.png`(その図面)。迷ったら似た見本を開いて同じ書き方にする。

---

## 0. 全体の約束

| 約束 | 内容 |
|---|---|
| 分からない値 | 推測で埋めない。`null` にして `quality.review_reasons` に理由を書く |
| 根拠 | 決めた値は `extraction.evidence` に「図面のどこを見たか」を1行で書く(例: `"material": "表題欄 材質欄『SUS303』"`) |
| コード値 | `material.grade` `supply_code` `surface.code` `heat_treatment.code` `process_main` は **config に有る正規値だけ**。無ければ近い値にせず `null` + review(config に aliases を足す提案を notes に) |
| 数える特徴 | 「1か所=1」。`n-` `n×` 表記はその数。対称・両面は実際の加工か所数 |
| 書き終えたら | 事実ファイルを `python 【6】DATA/run.py put <ページID> <事実ファイル> --done`(状態 DONE・日時・モデル名・検査はアプリが入れる。2026-11-19。価格もアプリが計算する) |

---

## 1. ページの種類

| 項目 | 値 | 決め方 |
|---|---|---|
| `materials` | 材料が2つ以上の図面だけ(溶接品など)。素材ごとに `{no(図面の丸数字・部品欄の番号), process_main・features(その部品1個の加工), name, shape: plate/round/pipe, grade, grade_raw, sizes か dia・len か od・wall・len, qty, spec}`。1つの図面には書かない |
| `page_kind` | `drawing` 部品図 / `assembly_drawing` 組立図 / `quote_doc` 自社の見積書 / `order_doc` 客先の注文書 / `supplier_quote` 仕入先・外注先の見積 / `spec` 仕様書 / `other` | PDFには図面以外も混ざる(サンプルの 20210325110714234 は 見積書→注文書→仕入見積→熱処理FAX→図面2枚) |
| `quote_target` | true / false | 部品図・組立図で、こちらで作る物なら true。ばね・購入品・書類は false |
| `skip_reason` | 文 | false の理由(例: コイルばね=機械加工対象外) |
| `document` | dict | 書類ページの中身(見積No・日付・宛先・明細行・単価)。**実績価格の宝庫なので必ず書き写す** → 見本 `20210325110714234_p001.json` |
| `actual` | dict | 実績の売値・買値。同じPDF内の書類で分かればAIが書く。ふだんはユーザーが見積アプリの「実績を入力」で入れる。形式(v2): `sell`(単価・数量・日付・出典・結果)/ `buy.lines`(区分・工程・金額・個orロット・仕入先)/ `tags` / `note` → `docs/実績と考察.md` |

## 2. header(誰の・何を・いくつ)

| 項目 | 決め方 | 注意 |
|---|---|---|
| `customer` | 見積の宛先。**同じPDF内の見積書/注文書の宛先 > FAXの端の会社名 > 図枠の会社名**。読んだ事実だけを書く。お客様・仕入先・自社の振り分けは、設定 → 客先「客先の決め方」に合わせてアプリがする(読んだ値は `customer_rule.read` に残る) | 図枠の会社は図面の持ち主で、宛先と違うことが多い。`db/customers.yaml` の正式名に寄せる |
| `fax_from` | FAXの端(上・下・逆さ)に印字された送り元の会社名 | |
| `drawing_owner` | 表題欄・図枠の社名 | |
| `customer_dept` / `contact` | 書類にある課名・担当(例: 生産課 / 石田様) | |
| `drawing_no` | 表題欄の図番(DWG No.・図面番号・パート番号) | 手書きの社内番号(例 SE2100239, OK21/00201)は notes へ |
| `part_name` | 品名・部品名・TITLE | 見積書に品名があればそちらを優先 |
| `device_name` | 装置名・機械名・部分名称 | |
| `quantity` | 個数欄・数量欄。書類に数量があればそちら | 書かれていなければ **1** と書き `quantity_source` に「記載なし→1と仮定」+ review。組立品の部品は「図面個数 × 台数」 |
| `quantity_source` | どこから取ったか | |

### purchased(購入品。2026-11-02)
| 項目 | 決め方 | 注意 |
|---|---|---|
| `purchased.maker` | 購入品のメーカー(例 MISUMI / ミスミ) | 図面・部品表でメーカーと型番が特定できた時だけ。推測しない |
| `purchased.model` | 購入品の型番(図面の表記そのまま) | アプリがメーカー=ミスミなら ミスミ → だめならモノタロウ で数量1の価格を取り、材料費に入れる(`material_quote_web.misumi` / `monotaro`。取れない時は `purchase_fail`)。白銅の材料見積の対象にはしない |

## 3. material(材質と仕入れ方)

| 項目 | 決め方 |
|---|---|
| `grade_raw` | 図面の表記そのまま(例: `S45C or S50C`、`MC(青)`、`超硬(G5相当)`) |
| `grade` | `config/materials.yaml` の正規名。aliases で引く(`MC(青)`→`MCナイロン`)。「A or B」は安い方/先に書かれた方 |
| `shape` | `flat`(角物・板)/ `round`(丸物)/ `hex` / `sheet` / `spring` |
| `supply_code` | **図面には書かれない。** `config/estimate_rules.yaml` の `supply_default` で決める(下表)。社内の指定(材料欄の「6F」等)があればそれを優先し `supply_raw` にも書く |

| 部品 | supply_code | 例(見本) |
|---|---|---|
| 鋼の角物(治具・ブロック) | `HOT_6F` | AB010 心出し治具、バッファシュートレール |
| SUSの角物 | `COLD_CUT` | 図面の持ち主会社Y系ブロック類 |
| アルミの角物 | `PLATE` | インデクサー Plate |
| 樹脂の角物 | `RESIN_PLATE`(MCナイロンは `RESIN_CAST`) | ベース(MC青) |
| 全面粗い(Ra25)厚板で穴だけ | `PLATE_PROFILE_CUT` | SUS304 プレート |
| 板厚そのまま外形を切るだけ | `SHEET_AS_IS` | 塩ビ板、シリコンゴム板 |
| 鋼・SUSの丸物 | `ROUND_MIGAKI`(公差 h7 なら `ROUND_GROUND_H7`) | ローレットツマミ、ノズル(超硬) |
| 樹脂の丸物 | `RESIN_ROD` | フローセル押サエ(POM) |
| 太径・特殊材の丸物 | `ROUND_PEELED` | 砥石シャフト、電極板(CuW) |

## 4. 表面処理・熱処理

| 項目 | 決め方 |
|---|---|
| `surface.raw` / `surface.code` | 表題欄の処理欄・注記。**選択肢が印字された表題欄は丸数字(①)が付いたものだけ**(AB010: ①黒染)。コードは `processes.yaml surface_treatments`。脱脂は `DEGREASE`、なしは `NONE`。ゴム・ウレタンのライニング(溶着)は `URETHANE_LINING`(アプリが加工工程「ウレタンライニング」= t10×100×100以内 一律60分・LINING 5,000円/h、超えたら体積比例。2026-11-06) |
| `heat_treatment.raw` / `code` / `hardness` | 焼入れ・調質・高周波・窒化の指示。コードは `processes.yaml heat_treatments`。見積書の備考で方法が変わっていればそちら(バッファシュートレール: 図面は高周波 → 「形状的に全面焼き」で `QUENCH`) |

## 5. dimensions(大きさ)

| 項目 | 決め方 |
|---|---|
| `finished_sizes` | 外形の3辺(mm)を **小さい順**。丸物は `[D, D, L]` |
| `diameter_mm` / `length_mm` | 丸物(旋盤物)の最大外径と全長。旋盤物は必須 |
| `source` | `dimension_line`(寸法線の数値)/ `title_block` / `scale_estimate`(尺度から推定=要確認) |

確認のしかた: 表題欄に重量があれば `外形体積×比重` と比べる(インデクサー: 計算176g ≥ 表題欄159.99g → 切欠分軽いので妥当)。

## 6. features(数える特徴)— 価格に直結

### 穴 `holes`: `[{"kind", "count", "dia_mm" または "thread", "depth_mm", "note"}]`
- `depth_mm` = 穴の深さ(貫通穴はその部分の板厚・長さ)。**φ4以下のキリ穴は必ず書く**(細穴・深穴の時間がこれで決まる)。読めなければ null にして review に書く。
- 細い穴の分け方(2026-10-29 ユーザー指示): **φ0.5以下で深さ5D以上(深さ ≥ 径×5)だけ `fine_holes`(放電)**。それ以外の φ1未満の穴(φ0.5超、または5D未満)は `holes` の `through` / `blind` に `dia_mm` と `depth_mm` を書く(キリ加工)。

| kind | 対象 | 図面の書き方の例 |
|---|---|---|
| `through` | キリ穴・貫通穴・小径の横穴 | `4-6キリ`、`2-φ4.5`、`φ1.5` |
| `blind` | 止まり穴(ねじ無し) | `2-φ5深さ6` |
| `tap` | めねじ(下穴込みで1) | `7×M3`、`2-M6×1深さ12`、`M3通し` |
| `reamer` | H7等の精密穴・リーマ・ボーリング穴 | `3×φ5M6(-0.001/-0.009)`、`φ25.4H8`、`φ6H7深さ3.5` |
| `counterbore` | 座ぐり付きの穴(キリ+座ぐりで1) | `2-5.5キリ9.5ザグリ深6.5`、`6×φ4.5⌴8▽4.5` |
| `pin` | ピン圧入穴 | |

### 個数で数える項目

| 項目 | 1か所の例 |
|---|---|
| `step_count` | 段・切欠・L字・逃げ・外形輪郭(旋盤物は径の段) |
| `pocket_count` | ポケット・窓・切欠きの大きい凹み |
| `slot_count` | 長穴・溝(すり割り・キー溝は別項目) |
| `keyway_count` / `slit_count` | キー溝 / すり割り |
| `groove_count` / `thread_cut_count` / `taper_count` / `knurl_count` | 旋盤の溝・逃げ / おねじ・ねじ切り / テーパ / ローレット |
| `chamfer_count` | **指示のある** C・R(糸面取りは数えない)。`2-C2`=2 |
| `deep_hole_count` | 深穴(L/D>5、エアー通路)。**`holes` / `fine_holes` に `depth_mm` を書いた穴は数えない**(アプリが深さで判断する) |
| `hex_socket_count` / `helisert_count` | 六角穴 / ヘリサート |
| `tight_tolerance_dims` | **±0.01以下と、はめあい公差(H7・h7・g6 など)の数**(±0.05・±0.02 は数えない。2026-10-30 ユーザー指示) |
| `geometric_tolerances` | `[{"type": "平行度", "value_mm": 0.005, "datum": "A"}]`(平面度・直角度・同軸度…) |
| `grind_faces` / `grind_cyl_count` | G(研削)記号の付いた面数 / 研削が要る径の数 |
| `lap_count` / `buff_count` | ラップ / バフ仕上げ |
| `fine_holes` | **φ0.5以下で深さ5D以上**の微細孔 `[{"dia_mm": 0.38, "depth_mm": 17, "count": 1}]`(細穴放電)。`depth_mm` は必ず書く |
| `marking_count` | 刻印・電気ペンで図番記入 |
| `plug_glue_count` / `insert_glue_count` | 栓の接着 / 磁石など部品の埋込接着 |
| `assembly_minutes` | 組立図の組立・接着時間(分/台)。目安: 小箱の接着組立 60 |
| `clean_pack` / `inspection_report` | クリーン洗浄・梱包の指示 / 検査表(成績書)提出の指示 → true |
| `setups_estimated` | **段取り数**=加工のために向きを変える回数。加工が要る方向(上・下・前後左右)の数 + 研削など別機械。旋盤物は 両端で2、横穴/フライスが有れば +1。旋盤+フライスは `setups_lathe` に旋盤分 |
| `faces_to_machine` | 外形の削る面の数。通常は書かない(仕入区分から自動: 6F=0, 2F=4, 切断=6)。仕入区分と違う時だけ書く |
| `wire_cut_length_mm` | ワイヤーカットの輪郭長 |

## 7. 加工種別・精度

| 項目 | 値 |
|---|---|
| `process_main` | `mill`(角物)/ `lathe`(丸物)/ `lathe+mill`(丸物+横穴・キー溝・PCD穴)/ `resin`(樹脂。丸物は寸法に径を入れる)/ `grind`(研削が主: 超硬ピン・ノズル)/ `sheet_cut`(板の切り出しだけ)/ `sheet_flat`(板金板物)/ `sheet_bend`(板金曲げ)/ `sheet_weld`(板金溶接)/ `cut_weld`(切削溶接)/ `assembly`(組立図)/ `machining5` / `other`。板金の見分け方は下の「板金の分け方」 |
| `precision_class` | `general` 普通公差中心 / `precision` 厳しい公差3か所以上 or 幾何公差0.02〜0.05 / `ultra` 幾何公差≤0.01・研削G・ラップ・±0.02 |

### 板金の分け方
**板金の分け方(2026-10-22 ユーザー指示)** — 板厚が均一の板から作る部品は「板金」:
| process_main | 名前 | 見分け方 |
|---|---|---|
| `sheet_bend` | 板金曲げ加工 | 板厚が均一で曲げがあり、**内R・外Rの特別な指示が無い**(板厚4.5以下はほとんどこれ。t6 などでも形がこれなら板金曲げ) |
| `sheet_flat` | 板金板物 | 板厚が均一で**曲げが無い**板(レーザー等で外形・穴を抜くだけ) |
| `sheet_weld` | 板金溶接 | **6mm 以下の板だけ**を溶接して組む(溶接記号・溶接の指示がある) |
| (板金ではない)`cut_weld` | 切削溶接 | 丸い素材(パイプ・フランジ)・6mm を超える板・削る指示のある部品を溶接した物(2026-12-24 ユーザー指示。順番は 見積もり依頼.md 3.2d) |
| (参考)`sheet_cut` | 切断 | 板厚そのままの板を四角く切るだけ(塩ビ板・ゴム板など) |
- 板金は次も書く: `features.bend_count`(曲げの数)・`features.blank_sizes_mm`(展開寸法 [板厚, 幅, 長さ]。曲げを伸ばした大きさ。分からなければ 外寸の和 − 曲げ数×約1.7×板厚 で概算し review に書く)・溶接は `features.weld_length_mm`(溶接の長さ合計)か `weld_count`(か所数)。外形の切り欠き・U溝は `slot_count`(と `slot_depth_mm`)、穴・タップは holes。
- 板厚が均一でも、削って形を作る(段・ポケット・精密な面)部品は板金ではなく `mill`。

## 8. 人とアプリが使う項目(AI は触らない)

| 項目 | 意味 |
|---|---|
| `adjust.drawing_factor` | 図面ごとの補正値(アプリの一覧で入力)。1.0=なし |
| `adjust.override_unit_price` | 単価の手入力(計算を上書き) |
| `adjust.remark` / `note` | 見積書の備考欄 / 社内メモ |
| `estimate` | 計算結果(材料・加工の内訳・外注・原価・売価・数量別単価・状態・理由)。`run.py price` が上書きする |
| `weights` `process_steps` `pricing` `material_pricing` | 計算で同期される派生値(社内TXT互換) |
| `quotes` | この図面を載せた見積書の番号の履歴 |
| `provenance.processed_at` | データ処理日(取り込んだ日時)。一覧の「処理日」と並び順(新しい順)に使う。`run.py ingest` が入れる。無いJSONは最初の保存時に画像の日時で固定される |
| `fact_edits` | 人(アプリの「読み取り内容を訂正」)が事実を直した履歴。1件 = `{at, by, field, label, old, new, note}`。**AIはこの項目を上書きしない**(AIの読み違いの記録として手順書の改善に使う) |
| `quality.resolved_reasons` | 人が「確認済み」にした要確認理由 `{reason, at, by, note}`(review_reasons から移る) |
| `extraction.reviewed_by` / `reviewed_at` | 最後に人が確認・訂正した人と日時 |

## 9. 状態(status)の意味

| 状態 | 意味 | 次にすること |
|---|---|---|
| `TODO` | 取り込んだだけ。事実が未入力 | AI が読む(docs/AI作業手順.md) |
| `NEEDS_REVIEW` | 価格は出たが、読み取りに不確かな点がある(理由が出る) | 人が図面を見て確認 → JSON を直すか、そのまま採用 |
| `NEEDS_INPUT` | 材質の単価が無い等で価格が出せない | config に値を足す |
| `OK` | 見積書にしてよい | チェックして Excel |
| `SKIP` | 見積対象外(書類・ばね等) | — |


## 金額の調整・決定・仕入れ先候補・AI推定(2026-10-22 追加。ユーザー指示)
見積アプリの「読み取り内容を訂正 → 金額の計算と決定」で人が入れる値と、見積もりAIの推定。詳しい形は `src/quote/pricing_edit.py` の先頭。
| 項目 | だれが書く | 中身 |
|---|---|---|
| `adjust.rule_overrides` | 人(画面) | この図面だけのルール `{"charge_rates": {"MILL": 6000}, "sell_factor": 1.3}` |
| `adjust.minutes` | 人(画面) | この図面だけの工程の分数 `{"part:外形・面": 12}`(キーは 区分:工程名) |
| `adjust.material_yen` | 人(画面) | この図面だけの材料費(円/個) |
| `adjust.decided` | 人(画面) | 決めた原価・売価 `{"cost", "unit_price", "qty", "note", "at", "by"}`。計算値(`estimate`)とは別に持つ |
| `adjust_history` | 画面 | 上の変更の履歴(足すだけ) |
| `sourcing.candidates` | 人(画面) | 仕入れ先候補 `[{"supplier", "process", "quote_yen", "note", "at"}]` |
| `ai_estimate` | 見積もりAI | 推定(仕入れ先候補・想定の買値・読めない事実の補完)。書き方は `見積もり依頼.md` の 2.5 |
- 画面で「全体のルール」を選んで保存した変更は、`config/estimate_rules.yaml`(加工チャージ・販売係数。rule_version に `.u1` 等が付く)か `config/corrections.yaml`(補正)に入り、`docs/見積ルール.md` に1行残る。

## 切削の数え方(2026-10-23 追加。ユーザー指示)
| 項目 | 数え方 |
|---|---|
| `features.heavy_cut_count` | 重切削: ブロックから形状を大きく削り出すか所(深い段・コの字の溝・逃げ・大きな切欠き)。時間は下の削る体積から計算 |
| `features.light_cut_count` | 軽切削: 浅い段・小さな切欠きなど小さな削り |
| `features.heavy_cut_volume_cm3` | 重切削で**削り取る体積の合計**(cm³)。削る部分ごとに 幅×長さ×深さ(mm)を足して 1000 で割る。例: 20×40 深さ15 の段 と 10×60 深さ8 の溝 → (12000+4800)/1000 = 16.8。読めなければ書かない(アプリが外形から推定し要確認にする)。2026-12-20 |
| `features.light_cut_volume_cm3` | 軽切削で削り取る体積の合計(cm³)。書き方は重切削と同じ |
- 板材に穴と面取りだけの部品は、どちらも 0(書かないでよい)。
- 6F材などのブロックから L 字・コの字・段付きを削り出す部品は必ず数える(例: Z0095-10-011 シューターシリンダヒンジ = 重切削3・軽切削2)。
- 読み取りで足りない工程は、人が訂正画面の「＋工程を追加」で足せる(adjust.extra_items)。AI はここを書かない。

## 公差 `dimensions.tolerance`(2026-10-23 追加。テックス入力の「公差」の列に使う)
- 寸法に付いた一番厳しい ± 公差の幅を文字で書く。例: `18±0.1` → `"0.1"`、`30 0/-0.1` → `"0.1"`、`5.9 0/-0.05` → `"0.05"`。
- はめあい記号(H7・h6 など)だけ、または普通公差の表だけの図面は書かない(テックス入力では 0.1 として入る)。
- 人は訂正画面の「公差」の欄で直せる。


## 再解析(2026-10-23 追加。ユーザー指示)
図面詳細の「再解析」ボタン、または【3】から【2】へフォルダを戻すと、アプリが次のように書いてから TODO に戻す(AIは読むだけ。`answer` だけ書く)。
| 項目 | 中身 | 書く人 |
|---|---|---|
| `extraction.reanalyze.comment` | ユーザーのコメント(何が違うか)。**再解析で一番優先する指示** | アプリ(ユーザー) |
| `extraction.reanalyze.memos` | それまでの「訂正のメモ」「変更のメモ」(新しい順、最大10件) | アプリ |
| `extraction.reanalyze.from_status` / `from_by` / `at` / `by` | 戻す前の状態・前に読んだモデル・戻した日時・戻した理由(ボタン/フォルダを戻した) | アプリ |
| `extraction.reanalyze.filled_fields` | 古い JSON に無かったので、今のひな形から足した項目(中身は空。AIが埋める) | アプリ |
| `extraction.reanalyze.answer` | コメントとメモをどう反映したか(1〜3行)。反映できなかった時はその理由 | **AI** |
| `extraction.priority` | 優先して読む印(再解析は自動で付く) | アプリ |
| `reanalyze_history` | 再解析を頼んだ記録(足すだけ) | アプリ |
- 古い JSON は項目が足りないことがある → 再解析の時にアプリが「足りない項目だけ」ひな形から足す(あるものは変えない)。まとめて全部を作り直すことはしない。
- 人の値の優先順位: **再解析のコメント(一番新しい人の指示) > `fact_edits`(人の訂正) > AIの読み取り**。`adjust`・`decided`・`actual`・`sourcing` は再解析でも変えない。


## 分類・一括修正(2026-10-23 追加。ユーザー指示)
| 項目 | 中身 | 書く人 |
|---|---|---|
| `category` | 分類。【1】のサブフォルダから取り込んだ時はそのフォルダ名(無ければ `provenance.case_folder` を表示)。人が自由に変えてよい | アプリ・人(**AIは触らない**) |
| `quality.user_ok` | 人が一括修正で「OK」にした印(計算の理由が残っていても状態は OK) | 人 |
| `skip_reason` | 人が SKIP にした時は「ユーザーがSKIPにした(一括修正)」。再解析で外れる | 人・アプリ |
- 一括修正で直した値は `fact_edits` に残る(状態の変更は `field: "status"`)。状態を TODO にするのは「再解析」と同じ(コメントが無ければ定型文)。


## 外注費・原価タブ(2026-10-24 追加。ユーザー指示)
| 項目 | 中身 | 書く人 |
|---|---|---|
| `adjust.subcontract_yen` | 外注費(円/個)。**人が入れた時だけ**(解析からは求めない)。見積原価に足す | 人(図面詳細の「原価」タブ・一覧) |
| `estimate.subcontract.yen_per_piece` | 上の値(計算結果に写したもの) | アプリ |
- テックス入力用 JSON: 材料→材料費単価 / 加工→加工費単価 / 外注費→外注費単価(入れた時だけ) / 処理(熱処理・表面処理+送料)→処理費単価 / 売価→単価。原価単価・金額はテックスが計算する。
- 図面詳細の「原価」タブの入力は一覧の直接入力(`/api/list_edit`)と同じ扱い(原価単価・加工単価 → 図面補正、単価 → この図面の粗利率、金額 → 単価=金額÷数量)。


## 解析前の人の入力と不一致(2026-10-24 追加。ユーザー指示)
| 項目 | 中身 | 書く人 |
|---|---|---|
| `fact_edits[].phase` | `before_ai` = 解析の前に人が入れた(TODO のまま)/ `after_ai` = 解析の後の訂正 | アプリ |
| `extraction.user_prefilled` | 解析前に人が入れた日時 | アプリ |
| `ai_conflicts` | `{項目キー: {"ai": AIが読んだ値, "human": 人の値, "at": 見つけた日時}}`。人の値と違った所。図面詳細の「読取内容」で色を変えて出し、「解析反映」でAIの値を採ると消える | アプリ |
| `【6】DATA/db/human_facts.jsonl` | 人が入れた事実の記録(1行1件。AIが JSON を書き直しても人の値を戻せるように) | アプリ |
- 人の値が優先。AIは図面から読んだ値を書き、アプリが30秒ごとの見回りで人の値に戻して違いを `ai_conflicts` に残す。


## 加工の上書き(2026-10-25 追加。ユーザー指示「上書きに統一」)
| 項目 | 中身 | 書く人 |
|---|---|---|
| `adjust.machining_override` | 加工(円/個)の手入力の上書き。原価タブ・一覧の「加工」「見積原価」で入る(見積原価なら 原価−材料−処理−外注)。解析ページの値(工数・チャージ・補正・図面補正)は変えない | 人 |
| `estimate.machining.analysis_yen_per_piece` / `override` | 上書き中の時、解析ページから計算した加工(円/個)と上書き中の印 | アプリ |
- 「解析反映」(原価タブの加工単価・原価単価の横)で上書きを消すと、解析ページの値(人が解析ページで直した工数などを含む)に戻る。
- 上書きは1個あたりの固定値なので、数量別の見積(5個・10個)でも同じ加工費になる。


## 材料候補・材料見積(2026-10-27 追加。ユーザー指示)
| 項目 | 中身 | 書く人 |
|---|---|---|
| `material_candidates` | 材料屋ごとの候補(材料・商品コード・加工コード・サイズ・員数・理由)。合う物が無ければ `status: "none"`(白銅対象なし)。書き方は 見積もり依頼.md 2.6 | 解析AI |
| `material_pick` | `{材料屋: {code, process_code, size, qty, note, at}}`。図面詳細の「材料候補」で人が直した値。AIの候補より優先 | 人 |
| `material_quotes` | 「材料見積」で入れた記録 `{supplier, at, files}` | アプリ |
- 材料屋の設定(カタログ・公式フォーマット)は `config/material_suppliers.yaml`。増やす時はそこに足す。
- 「材料見積」で作るファイル: 【4】の「見積もり準備」に、白銅の format.csv(34列・CP932)と貼付けExcel(6列)。終わった物は人が「見積もり確定」へ移す。

## 【7】archive(2026-10-30)
- 使わなくなった解析済みの図面を `【7】archive\<フォルダ>\` へページ単位で移す。一覧・再計算・材料見積準備・AI解析の対象にしない(状態で「archive」を選んだ時だけ一覧に出る)。
- JSON自体に archive の項目は無い(置き場所が状態)。archive の中の図面は変更不可(「戻す」で【3】へ)。
- 規則: TODO→SKIPだけ / SKIP→TODO・削除(`【7】archive\_削除済み` へ移す。同じPDFの再取り込みは警告)/ archive→戻すだけ / 状態が混ざった選択は一括変更不可。
- 移動は `db/archive_journal.json`(移動一覧)に書いてから行い、止まっても起動時・見回りで続きから再開する。
- `db/archive_index.json` … 一覧の1行と、類似検索・材料曲線・実績比較に使う簡易JSON。`config/archive.yaml` の `include_in_analysis: false` で計算・検索から外せる。
