"""接続の記録: 接続 → 操作 → 切断 が日ごとのファイルに残る"""
import json

from quote import access_log as a


def test_connect_action_disconnect(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(a, "LOG_DIR", tmp_path / "access")
    monkeypatch.setattr(a, "KNOWN", tmp_path / "known_pcs.json")        # 本物の接続PCの一覧に書かない
    monkeypatch.setattr(a, "_known", {})
    monkeypatch.setattr(a, "_clients", {})
    monkeypatch.setitem(a._names, "10.0.0.5", "PC5")
    a._announce("10.0.0.5", "/")
    a._clients["10.0.0.5"] = {"first": 0, "last": 0}
    a.action("10.0.0.5", "再解析に戻した", ["X_p001"], "穴はM6")
    a.sweep_idle()
    f = next((tmp_path / "access").glob("*.jsonl"))
    ev = [json.loads(ln)["event"] for ln in f.read_text(encoding="utf-8").splitlines()]
    assert ev == ["connect", "action", "disconnect"]
    out = capsys.readouterr().out
    assert "PC5(10.0.0.5)" in out and "再解析に戻した: X_p001" in out


def test_pc_user(tmp_path, monkeypatch):
    """だれの PC か: 名前を入れて残る・IP から PC名に変わっても引き継ぐ・空で消える(2026-12-22)"""
    import pytest
    from quote import access_log as a
    monkeypatch.setattr(a, "KNOWN", tmp_path / "k.json")
    monkeypatch.setattr(a, "_known", {})
    monkeypatch.setattr(a, "_known_loaded", [True])
    a._known_note("10.0.0.5", "10.0.0.5", "2026-12-22T10:00:00")
    assert a.set_user("10.0.0.5", "  山田  太郎 ")[0]["user"] == "山田 太郎"
    a._known_note("10.0.0.5", "PC-X", "2026-12-22T11:00:00")
    assert a._known["PC-X"]["user"] == "山田 太郎" and "山田" in (tmp_path / "k.json").read_text(encoding="utf-8")
    assert "user" not in a.set_user("PC-X", "")[0]
    with pytest.raises(ValueError):
        a.set_user("ない", "x")


def test_supplier_basic(tmp_path, monkeypatch):
    """白銅のお届け先は db/ の値を使う(GitHub の設定には入れない)"""
    from quote import material_quote as mq, supplier_basic as sb
    monkeypatch.setattr(sb, "FILE", tmp_path / "s.json")
    assert (mq.config()["hakudo"]["web"].get("delivery_code") or "") == ""
    sb.save({"supplier": "hakudo", "delivery": "099"})
    assert mq.config()["hakudo"]["web"]["delivery_code"] == "099"
    sb.save({"supplier": "hakudo", "qty": 5, "qty_mode": "drawing"})              # お届け先は変わらない
    assert mq.config()["hakudo"]["web"]["delivery_code"] == "099"
    rec = {"material_pick": {"hakudo": {"code": "152000", "process_code": "DW", "size": "10x30x150"}}, "header": {"quantity": 3}}
    assert mq.choice(rec, "hakudo")["qty"] == 3 and mq.choice({**rec, "header": {}}, "hakudo")["qty"] == 5
    sb.save({"supplier": "hakudo", "qty_mode": "fixed"})
    assert mq.choice(rec, "hakudo")["qty"] == 5


def test_reset_clears_quotes_but_keeps_human_and_locked(monkeypatch):
    from quote import price_lock, shinx_auto, supplier_basic as sb
    monkeypatch.setattr(shinx_auto, "settings", lambda: {"qty": 4, "qty_mode": "fixed", "days": 60, "delivery": "x", "enabled": True})
    q = {"items": {"k": {"ok": True, "unit_price": 1}}, "confirmed": "k"}
    rec = {"provenance": {"input_at": "2999-01-01"}, "material_quote_web": {"hakudo": dict(q), "shinx": dict(q), "misumi": dict(q)},
           "material_pick": {"hakudo": {"code": "1", "qty": 10}, "shinx": {"proc": "K", "mat": "52", "size": [1, 2, 3], "qty": 10}}}
    assert sb._target(rec, "hakudo") == sb._target(rec, "shinx") == "hit"
    sb.clear(rec, "hakudo")
    sb.clear(rec, "shinx")
    assert list(rec["material_quote_web"]) == ["misumi"] and rec["material_pick"]["hakudo"] == {"code": "1"} and rec["material_pick"]["shinx"]["qty"] == 4
    assert sb._target(rec, "hakudo") == "none"
    monkeypatch.setattr(price_lock, "of", lambda r: {"at": "x"})
    assert sb._target({"material_quote_web": {"hakudo": q}}, "hakudo") == "lock"
    assert sb._target({"material_quote_web": {"shinx": q}, "provenance": {"input_at": "2020-01-01"}}, "misumi") == "none"
