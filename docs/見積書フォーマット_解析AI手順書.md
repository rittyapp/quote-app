# 見積書フォーマット 解析AI手順書(2026-12-20)

ユーザーが登録した見積書のひな形(Excel)を読み、**見積アプリが「どのセルに何を書き込むか」** を決める作業の手順。
見積アプリは、ここで決めた `mapping.yaml` と `見積書の型.xlsx` だけを使って見積書を作る(図面の中身は渡さない。アプリが渡す情報は下の「アプリが差し出す情報」)。

## 0. 場所と約束
- フォルダ: `【4】提出用見積もり\見積書フォーマット\<名前>\`(依頼文 `解析依頼.md` がここにある)
- `原本.xlsm` / `原本.xlsx` … **読むだけ。変更しない**(ユーザーが渡した物。ユーザーは自由に開いて直してよいが、アプリは使わない)
- `見積書の型.xlsx` … アプリが書き込むExcel。**あなたが原本から作り直す物**
- `mapping.yaml` … 割り振り(あなたが書く)
- `meta.yaml` … `notes:`(直した内容を1行ずつ)だけ書き足してよい
- 絶対パスを書かない。作業用の一時ファイルは `【6】DATA\_作業用一時ファイル\`

## 1. アプリが差し出す情報(割り振る先の項目)
| 項目キー | 内容 | 例 |
|---|---|---|
| `customer` | 宛先(客先名+敬称まで入れた文字) | 株式会社〇〇 御中 |
| `contact` | 客先の担当者(敬称つき。無い時は空) | 石田様 |
| `staff` | 自社の担当者(出力の時に人が選ぶ。無い時は書き込まない。2026-12-21) | 井上 |
| `quote_no` | 見積番号(アプリが振る固有番号 = ひな形のファイル名_年月日-その日の通し番号) | 御見積書_20261221-01 |
| `quote_date` | 見積り作成日(日付) | 2026/12/20 |
| `output_date` | 出力日(日付) | 2026/12/20 |
| `delivery` `place` `terms` `validity` | 受渡期日・受渡場所・取引方法・有効期限 | 打合せにより |
| `title` | 見積りタイトル | Z0140 加工品 |
| `total` | 合計金額(**計算式**で入れる。値は入れない) | `G34+O34` |
| `company_tel` `company_fax` `company_address` | **割り振らない**(2026-12-21: 自社の名前・住所・TEL・FAX はひな形の文字のまま使う。アプリは書き込まない) | |
| 明細(blocks) | 1行=1図面: `drawing_no`図番 `part_name`品名 `qty`数量 `unit_price`単価 `amount`金額 `remark`備考。表の左の連番列は `no`(型のまま残す) | |

値が無い項目はアプリが書き込まない(型の文字が残る。`customer` `contact` `title` だけは空白にする)。

## 2. 手順
1. 原本を `openpyxl` などで読み、セルの文字・結合・罫線・数式を調べる(押印などの画像・図形は壊さないこと = 次の 3. の注意)
2. 項目ごとに「値を入れるセル」を決める。見出しの**右の罫線つきの空欄**が値のセル。見出しの文字そのものが入力位置を示している物(例 `客先` `担当者名` `出力日`)は、その**セル自身**に書く
3. **同じ項目が複数ある時(1枚目・2枚目の写し)は `cells` に全部並べる。** 計算式が入っている欄(例 2枚目のタイトル `=D11`)は並べない
4. 明細の表: 見出し行(図面番号・品名・数量・単価・金額・備考)の列、最初のデータ行 `first_row`、行数 `rows`、小計のセル `subtotal`。表が左右に並ぶ(1枚目・2枚目)時は `blocks` を2つ書く
5. 原本の計算の誤り・入力の打ち間違いを `見積書の型.xlsx` で直す(合計金額の式・小計の `SUM` 範囲・2枚目の自社欄の食い違いなど)。**レイアウトは変えない**。直した内容は `meta.yaml` の `notes:` に1行ずつ書く
6. `python 【6】DATA/run.py qform-check <フォルダ>` を実行し、`OK` になるまで直す

## 3. 型を作る時の注意(アプリの書き込み方)
- アプリは **ExcelのXMLを直接直す**(押印の画像・書式・印刷設定を壊さないため)。あなたも型を作る時は openpyxl で保存し直さない(画像と図形が消える)。計算式を直す時は、既存の `quote_sheet.Book` が使える:
  ```python
  from quote.quote_sheet import Book
  bk = Book(open("原本.xlsm","rb").read()).to_xlsx().open_sheet("シート名")   # マクロ・計算キャッシュを外してxlsxにする
  bk.set("D12", formula="G34+O34")
  open("見積書の型.xlsx","wb").write(bk.full_calc().save())
  ```
- マクロ(VBA)は外して `.xlsx` にする(安全のため)。マクロが必要な処理が原本にある時は、`notes:` に書く
- 2枚目まで使うとき、アプリは印刷範囲を広げる(原本の改ページはそのまま使う)

## 4. mapping.yaml の形
```yaml
version: 1
sheet: 見積もり提出用（加工品）        # シート名
fields:
  customer: {cells: [C3, K3]}                          # 1枚目・2枚目
  contact:  {cells: [D4, L4]}
  quote_no: {cells: [H1, P1]}
  quote_date:  {cells: [H2, P2], format: date}
  output_date: {cells: [H3, P3], format: date}
  delivery: {cells: [D6, L6]}
  place:    {cells: [D7, L7], keep_if_empty: true}     # 値が無い時は型の文字(御社指定場所にて)を残す
  terms:    {cells: [D8, L8]}
  validity: {cells: [D9, L9], keep_if_empty: true}
  title:    {cells: [D11]}
  total:    {cells: [D12], formula: "G34+O34"}
  company_tel:     {cells: [G8, O8], template: "TEL {value}"}
  company_fax:     {cells: [G9, O9], template: "FAX {value}"}
  company_address: {cells: [H7, P7], template: "{value}"}
blocks:
  - {no: B, drawing_no: C, part_name: D, qty: E, unit_price: F, amount: G, remark: H, first_row: 14, rows: 20, subtotal: G34}
  - {no: J, drawing_no: K, part_name: L, qty: M, unit_price: N, amount: O, remark: P, first_row: 14, rows: 20, subtotal: O34}
```
- `cells` は結合セルなら**左上のセル**。`template` の `{value}` に値が入る。`format: date` は日付(シリアル値で入れる)
- 行数の合計(上の例は40行)を超える図面は、アプリが見積書を複数通(-1, -2…)に分ける

## 5. 終わったら
- `qform-check` が `OK`、変更したファイルの一覧を報告
- 迷った所(欄が複数ありそう・合計の式が分からない等)は推測で決めず、`meta.yaml` の `notes:` に「要確認: …」と書いてユーザーに聞く
