# calibration — 過去の実績を入れる場所

ここに過去の実績ファイル(TXT / CSV / JSON)を入れて、次を実行すると、仕入れ材料の補正値 k1 を実績から逆算します。

```
python tools/calibrate_material.py calibration --out calibration/suggested_k1.yaml
```

- 必要な列(TXT/CSV): `材質`, `材料`, `材料価格(円)`, `重さ(g)`(または `材料重量(g)`)
- JSON の場合: material.grade / material.supply_raw / weights.stock_g / material_pricing.actual_yen
- 材料の用語が未登録だと skip と表示されます → `config/supply_forms.yaml` の aliases に追加
- 基準単価(`config/materials.yaml`)が未設定の材質(樹脂など)は skip されます
- 提案は自動では config に反映されません。内容を見て `supply_forms.yaml` の k1 を更新してください
