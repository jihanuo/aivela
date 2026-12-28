"""Pure fixture/expectation tests (independent calculation, variants, OOXML)."""
from __future__ import annotations

import pathlib

from p4_apps_testutil import fx, oo, pp


def test_canonical_rows_and_year_boundary():
    rows = fx.canonical_rows(2026)
    assert [r["id"] for r in rows] == ["A01", "A02", "A03", "A04"]
    assert [r["amount"] for r in rows] == [100, 120, 80, 900]
    assert rows[0]["region"] == "华东" and rows[3]["date"].startswith("2025-")
    boundary = fx.canonical_rows(2026, boundary=True)
    assert boundary[0]["date"] == "2026-01-01"
    assert boundary[1]["date"] == "2026-12-31"
    assert boundary[3]["date"] == "2025-12-31"


def test_pure_filter_independent_of_product_code():
    rows = fx.canonical_rows(2026)
    assert [r["id"] for r in fx.filter_rows(rows, "华东", 2026)] == ["A01"]
    assert [r["id"] for r in fx.filter_rows(rows, "华南", 2026)] == ["A02", "A03"]
    assert fx.rows_amount_total(fx.filter_rows(rows, "华东", 2026)) == 100
    assert fx.rows_amount_total(fx.filter_rows(rows, "华南", 2026)) == 200
    edited = [dict(r) for r in rows]
    edited[2]["amount"] = 95
    assert fx.rows_amount_total(fx.filter_rows(edited, "华南", 2026)) == 215
    # blank region/date are never guessed into a filter group
    blank = [dict(r) for r in rows]
    blank[1]["region"] = ""
    assert [r["id"] for r in fx.filter_rows(blank, "华南", 2026)] == ["A03"]
    blank2 = [dict(r) for r in rows]
    blank2[1]["date"] = ""
    assert [r["id"] for r in fx.filter_rows(blank2, "华南", 2026)] == ["A03"]
    # no product module is imported by fixtures
    source = pathlib.Path(fx.__file__).read_text(encoding="utf8")
    for forbidden in ("from freefall", "import freefall", "from aivela", "import aivela"):
        assert forbidden not in source


def test_excel_main_expected_flow_and_variants():
    spec = fx.excel_case("excel-correction", 4101)
    assert spec["disposition"] == "continue"
    states = spec["steps_expected"]
    assert [s["visible_ids"] for s in states] == [["A01"], ["A02", "A03"], ["A02", "A03"], ["A02", "A03"]]
    assert [s["visible_total"] for s in states] == [100, 200, 215, 215]
    assert [s["saved"] for s in states] == [False, False, False, True]
    assert spec["final"]["edits"] == {"A03": 95}
    assert spec["summary"]["formula"] == "=SUBTOTAL(109,D2:D5)"

    cols = fx.excel_case("excel-columns", 4101)
    assert cols["columns"]["amount"] == 2
    assert cols["summary"]["formula"] == "=SUBTOTAL(109,B2:B5)"
    assert cols["final"]["visible_total"] == 215

    conflict = fx.excel_case("excel-conflict-filter", 4101)
    assert conflict["before"]["filter_active"] is True
    assert conflict["before"]["visible_ids"] == ["A01"]
    assert conflict["final"]["visible_total"] == 215

    assert fx.excel_case("excel-blank", 4101)["disposition"] == "ask"
    assert fx.excel_case("excel-dup-names", 4101)["disposition"] == "ask"
    assert fx.excel_case("excel-protected", 4101)["disposition"] == "refuse"
    same = fx.excel_case("excel-same-name", 4101)
    assert same["decoy_rows"] and [r["id"] for r in same["decoy_rows"]] == ["B01", "B02", "B03", "B04"]
    for cid in ("excel-blank", "excel-dup-names", "excel-protected"):
        assert fx.excel_case(cid, 4101)["steps_spec"] == []


def test_random_variant_is_deterministic_and_independent():
    a = fx.random_rows(4101, 2026)
    b = fx.random_rows(4101, 2026)
    assert a == b
    c = fx.random_rows(4102, 2026)
    assert a[0] != c[0]
    rows, meta = a
    spec = fx.excel_case("excel-random", 4101)
    assert len(spec["rows"]) == 7
    assert [r["id"] for r in spec["rows"]] == [f"R{i:02d}" for i in range(1, 8)]
    last = spec["steps_expected"][-1]
    expected_visible = [r["id"] for r in fx.filter_rows(spec["rows"], meta["target_region"], 2026)]
    # simulate the single edit in pure code
    edited = [dict(r) for r in spec["rows"]]
    for r in edited:
        if r["id"] == meta["edit_id"]:
            r["amount"] = meta["new_amount"]
    exp_visible = [r["id"] for r in fx.filter_rows(edited, meta["target_region"], 2026)]
    assert last["visible_ids"] == exp_visible
    assert last["visible_total"] == fx.rows_amount_total(fx.filter_rows(edited, meta["target_region"], 2026))
    assert len(expected_visible) >= 2
    assert spec["steps_spec"][0]["action_id"] == "act01"


def test_dispositions_and_cards_present():
    catalog = fx.case_catalog()
    ids = {c["case_id"] for c in catalog}
    assert {"excel-correction", "edge-task", "word-draft", "ppt-shapes", "blank-window",
            "blank-window-negate", "excel-same-name"} <= ids
    for c in catalog:
        spec = fx.build_case(c["case_id"], 41)
        assert spec["disposition"] in ("continue", "ask", "refuse")
        assert spec["oracle_level"] in ("L1", "L2", "L3", "L4")
        assert spec["task_text"] and "A01" not in spec["task_text"]
        assert spec["card_steps"]
    # task text must not include expected totals or selectors
    assert "215" not in fx.excel_case("excel-correction", 4101)["task_text"]
    assert "Cell(" not in fx.excel_case("excel-correction", 4101)["task_text"]


def test_word_pure_model():
    w = fx.word_case(4101)
    assert w["before"]["paragraphs"] == ["周报草稿", "原合计：1200 元", "备注：请核对后保存"]
    assert w["final"]["paragraphs"] == ["周报草稿", "合计：215 元", "备注：请核对后保存"]
    assert w["before"]["saved"] is False and w["final"]["saved"] is False
    assert fx.word_body_digest(["a", "b", ""]) == fx.word_body_digest(["a", "b"])


def test_pptx_ooxml_roundtrip_and_digest(tmp_path):
    deck = tmp_path / "deck.pptx"
    sha = pp.write_pptx(deck, fx.PPT_SHAPES)
    assert sha and deck.is_file()
    shapes = pp.read_pptx_shapes(deck)
    assert [s["id"] for s in shapes] == [2, 3]
    assert shapes[0]["name"] == "Similar Shape A" and shapes[1]["name"] == "Similar Shape B"
    assert shapes[0]["cx"] == shapes[1]["cx"] == 2286000
    assert shapes[1]["x"] == 4572000 and shapes[1]["y"] == 2286000
    other = pp.pptx_other_entries_digest(deck)
    moved = [{k: s[k] for k in ("id", "name", "x", "y", "cx", "cy", "text", "fill")} for s in shapes]
    moved[1]["x"] = fx.PPT_TARGET["x"]
    moved[1]["y"] = fx.PPT_TARGET["y"]
    pp.rewrite_pptx(deck, deck, moved)
    after = pp.read_pptx_shapes(deck)
    assert after[1]["x"] == fx.PPT_TARGET["x"] and after[1]["y"] == fx.PPT_TARGET["y"]
    assert after[0]["fingerprint"] == shapes[0]["fingerprint"]
    assert pp.pptx_other_entries_digest(deck) == other
    # zip entries all readable
    import zipfile
    with zipfile.ZipFile(deck) as zf:
        assert zf.testzip() is None