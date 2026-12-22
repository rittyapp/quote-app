from quote import customers


def test_register_and_resolve(tmp_path, monkeypatch):
    f = tmp_path / "customers.yaml"
    f.write_text("# コメント\ncustomers:\n  - name: 客先A株式会社\n    aliases: [客先A]\n", encoding="utf-8")
    monkeypatch.setattr(customers, "FILE", f)
    (tmp_path / "company.yaml").write_text("company_name: 株式会社見本商会 東京営業所\n", encoding="utf-8")
    from quote import company
    monkeypatch.setattr(company, "FILE", tmp_path / "company.yaml")
    recs = [(tmp_path / "a.json", {"header": {"customer": "客先P"},
                                   "quality": {"status": "NEEDS_REVIEW", "review_reasons": ["客先 客先Pが客先マスタに無い"]}}),
            (tmp_path / "b.json", {"header": {"customer": "客先A"}, "quality": {"review_reasons": []}}),
            (tmp_path / "c.json", {"header": {"customer": "株式会社見本商会"}, "quality": {"review_reasons": []}})]   # 自社は登録しない
    r = customers.scan_and_register(recs)
    assert r["added"] == ["客先P"]
    txt = f.read_text(encoding="utf-8")
    assert txt.startswith("# コメント") and '"客先P"' in txt and "auto:" in txt          # 追記だけ・別名も付く
    q = recs[0][1]["quality"]
    assert q["review_reasons"] == [] and q["status"] == "OK" and q["resolved_reasons"][0]["by"] == "app"
    assert customers.scan_and_register(recs)["added"] == []                                    # 2回目は何もしない
