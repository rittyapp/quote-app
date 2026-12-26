"""材料価格表の参考例(2026-12-26 ユーザー指示「一般的な価格で初期値に入っていてよい」)。会社の値ではない

- 棒 = 図面によく出る材質 × 直径。どの材質にも φ6・8・10・12・30・50 を入れる
- 価格は 2026年12月に通販・切り売りの店で見た 1m 売りの値段(税別)を 1kg あたりに直し、定尺1本に掛けた目安。定尺でまとめて買うと下がる
- memo「推定」= 近い材質・規格との比で決めた物。「参考」= 見た値段の間を埋めた物
- 端の無駄・切断しろ・時間は、直径と材質で変わることが分かるように入れた目安"""
from __future__ import annotations

BASE = (6, 8, 10, 12, 30, 50)
# 材質: (密度, {直径: 円/kg}, 区分, 足す直径, メモ)
_G = {
    "S45C": (7.85, {6: 1500, 10: 1300, 15: 1090, 20: 1020, 25: 850, 120: 850}, "steel", (9, 20, 22, 32, 80, 85), "参考"),
    "SS400": (7.85, {6: 555, 8: 520, 10: 395, 30: 360, 120: 340}, "steel", (9, 13, 14, 15, 16, 19, 20, 22, 25, 26, 28, 32, 45, 48, 60, 65, 100, 105), "参考"),
    "SCM440": (7.85, {6: 1950, 10: 1690, 20: 1330, 120: 1100}, "steel", (28, 40, 42), "推定"),
    "SUS303": (7.93, {6: 2500, 13: 2210, 20: 1850, 30: 1440, 120: 1430}, "sus", (4, 5, 7, 9, 11, 13, 14, 15, 16, 18, 19, 20, 22, 25, 26, 28, 32, 34, 35, 36, 38, 40, 42, 45, 48, 55, 65, 70, 75, 80, 95, 100, 110, 120), "推定"),
    "SUS304": (7.93, {6: 2300, 13: 2010, 15: 1840, 20: 1680, 25: 1460, 30: 1310, 120: 1300}, "sus", (3, 4, 5, 7, 9, 11, 13, 15, 16, 18, 19, 20, 22, 24, 25, 32, 34, 36, 38, 42, 45, 60, 70, 75, 100, 105), "参考"),
    "SUS440C": (7.7, {6: 3700, 20: 2700, 120: 2100}, "sus", (13, 16, 18), "推定"),
    "A5052": (2.68, {6: 3600, 30: 3450, 50: 2900, 120: 2800}, "alu", (13, 28, 32, 34, 35, 60, 65, 70, 75, 80, 85), "参考"),
    "A2017": (2.79, {6: 3700, 30: 3550, 50: 3000, 120: 2900}, "alu", (32, 34, 80, 85), "参考"),
    "C3604": (8.5, {6: 2200, 10: 1970, 20: 1180, 25: 1010, 120: 1000}, "brass", (18, 38, 40), "参考"),
    "POM": (1.41, {6: 2500, 30: 1800, 120: 1700}, "resin", (7, 40, 42, 48), "推定"),
}
_K = {"steel": (1.0, 1.0), "sus": (1.5, 1.25), "alu": (0.7, 1.0), "brass": (0.7, 1.0), "resin": (0.6, 1.0)}      # 切断の時間・切断しろ の倍率


def _rate(t: dict, d: float) -> float:
    ks = sorted(t)
    if d <= ks[0]:
        return t[ks[0]]
    for a, b in zip(ks, ks[1:]):
        if d <= b:
            return t[a] + (t[b] - t[a]) * (d - a) / (b - a)
    return t[ks[-1]]


def _spec(kind: str, d: float) -> str:
    if kind == "steel":
        return "h9" if d <= 60 else "黒皮"
    if kind == "sus":
        return "h9" if d <= 35 else "ピーリング"
    return "±0.1" if kind in ("alu", "brass") and d <= 50 else "押出"


def _bar(kind: str, spec: str, d: float) -> int:
    if spec in ("h7", "g6"):
        return 2000 if d <= 14 or kind == "sus" else 3000
    return {"steel": 2000 if d < 10 else 5500, "sus": 2000 if d <= 8 else 4000, "alu": 2000 if d > 60 else 4000, "brass": 2000 if d < 10 or d > 60 else 4000, "resin": 1000}[kind]


def _row(g: str, kind: str, rho: float, spec: str, d: float, rate: float, memo: str) -> dict:
    bar, (kt, kk) = _bar(kind, spec, d), _K[kind]
    y = 3.14159265 / 4 * d * d * bar / 1e6 * rho * rate
    n = next(i for i, x in enumerate((12, 30, 60, 1e9)) if d <= x)
    return {"grade": g, "spec": spec, "dia": d, "unit": "bar", "bar_mm": bar, "price": int(max(round(y, -1 if y < 10000 else -2), 100)), "end_mm": (5, 10, 20, 30)[n], "kerf_mm": round((1.5, 2, 2.5, 3)[n] * kk * 2) / 2,
            "cut_min": round((1, 2, 4, 8)[n] * kt, 1), "setup_min": (4, 4, 5, 8)[n], "as_is": spec not in ("黒皮", "ピーリング", "押出"), "memo": memo, "ref": True}


def items() -> list:
    out = []
    for g, (rho, t, kind, more, memo) in _G.items():
        for d in sorted({*BASE, *more}):
            out.append(_row(g, kind, rho, _spec(kind, d), d, _rate(t, d), memo))
        if g in ("S45C", "SUS303", "SUS304"):          # 研磨棒。h7 はみがき棒の 1.6倍(S45C)・1.2倍(ステンレス)の値段を見た。g6 は h7 の 1割増しとした
            k = 1.6 if kind == "steel" else 1.2
            for sp, x, mm in (("h7", k, memo), ("g6", k * 1.1, "推定")):
                out += [_row(g, kind, rho, sp, d, _rate(t, d) * x, mm) for d in (*BASE[:4], 16, 20, 30, 50)]
    return out


def counts() -> dict:
    """在庫表の参考例(本数)。φ6〜50 の基本の6種類だけ"""
    from .stock import item_key
    return {item_key(x): {"normal": 2, "count": 2, "low": 1, "memo": "参考例"} for x in items() if x["dia"] in BASE and x["spec"] not in ("h7", "g6")}
