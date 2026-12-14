import random
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from database.database import HistoryStore
from modules import nutrition as nu
from modules import post_text as pt
from modules import recommendation as rc

NOW = datetime(2026, 11, 19, 11, 0, tzinfo=ZoneInfo("Asia/Tokyo"))

REFERENCES = {
    "meals_per_day": 3,
    "salt": {"daily_target_g": 6.0},  # 1食の目安 2.0g
    "saturated_fat": {"energy_pct_target": 7},
    "dietary_fiber": {"daily_target_g": 18},  # 1食の目安 6.0g
    "cholesterol": {"daily_reference_mg": 200},
}


def item(menu_id, kcal, salt):
    return {"id": menu_id, "name": menu_id, "nutrition": {"calories": {"value": kcal}, "salt": {"value": salt}}}


def est(menu_id, sat, fiber):
    n = lambda v: {"value": v, "status": "estimated"}  # noqa: E731
    return {"menu_id": menu_id, "confidence": "medium",
            "nutrients": {"saturated_fat": n(sat), "dietary_fiber": n(fiber), "cholesterol": n(0), "carbohydrate": n(0)}}


def make_data(with_estimates=True, salad_salt=0.5):
    menu = {
        "source": {"official_updated_at": "2099-01-01"},
        "items": [item("パスタ", 500, 1.0), item("サラダ", 100, salad_salt), item("スープ", 100, 1.0)],
    }
    # 飽和脂肪酸はパスタ+サラダで3.0g → 3.0×9÷600×100 = ちょうど4.5%（丸めの境目を避けた値）
    estimates = {"items": [est("パスタ", 2.7, 4.0), est("サラダ", 0.3, 3.0), est("スープ", 0.5, 0.5)]} if with_estimates else {"items": []}
    tags = {"items": {"パスタ": ["主食", "肉"], "サラダ": ["副菜", "野菜"], "スープ": ["汁物"]}}
    return nu.NutritionData(menu, estimates, REFERENCES, tags)


def make_rec(data, menu_ids):
    ev = nu.evaluate_meal(data, menu_ids)
    return rc.Recommendation(menu_ids=menu_ids, names=menu_ids, staple_id=menu_ids[0], main_id=None, pattern="balance",
                             evaluation=ev, reasons=rc.build_reasons(data, menu_ids))


def build(data, menu_ids, slot=(11, 0), max_chars=1000, hashtags=("#tag",)):
    return pt.build_post_text(make_rec(data, menu_ids), data, slot=slot, max_chars=max_chars, hashtags=hashtags)


# ---------------------------------------------------------------------------


def test_official_and_estimated_values_are_labeled():
    text = build(make_data(), ["パスタ", "サラダ"])
    assert "塩分 1.5g（1日の目標6.0g未満の約25%）［公式］" in text
    assert "エネルギー 600kcal［公式］" in text
    assert "飽和脂肪酸 エネルギーの約4.5%（目標7%以下）［推定］" in text
    assert "食物繊維 約7.0g［推定］" in text
    # 推定値を使ったら、成分表の出典と推定の注意書きが必ず入る
    assert pt.MEXT_CITATION in text
    assert pt.ESTIMATE_NOTE in text


def test_without_estimates_no_mext_citation_and_omission_note():
    text = build(make_data(with_estimates=False), ["パスタ", "サラダ"])
    assert "［推定］" not in text
    assert pt.MEXT_CITATION not in text
    assert "飽和脂肪酸・食物繊維は、推定値がない料理を含むため省略" in text
    assert "（2099-01-01更新）" in text  # 公式データの更新日は常に書く


def test_heading_changes_by_slot():
    data = make_data()
    assert build(data, ["パスタ", "サラダ"], slot=(11, 0)).startswith("🍽 今日のお昼のサイゼ献立")
    assert build(data, ["パスタ", "サラダ"], slot=(15, 0)).startswith("🌆 夕ごはんの参考に")
    assert build(data, ["パスタ", "サラダ"], slot=None).startswith(pt.DEFAULT_HEADING)


def test_tip_for_salty_meal_with_soup():
    text = build(make_data(salad_salt=1.5), ["パスタ", "サラダ", "スープ"])  # 3.5g → 多め
    assert "スープは汁を少し残す" in text


def test_tip_for_salty_meal_without_soup():
    text = build(make_data(salad_salt=1.5), ["パスタ", "サラダ"])  # 2.5g → やや多め
    assert "粉チーズや塩は控えめ" in text


def test_no_prohibition_words():
    for menu_ids in (["パスタ", "サラダ"], ["パスタ", "サラダ", "スープ"]):
        text = build(make_data(salad_salt=1.5), menu_ids)
        for word in ("ダメ", "禁止", "食べてはいけない", "NG"):
            assert word not in text


def test_hashtags_and_disclaimer_are_at_the_end():
    text = build(make_data(), ["パスタ", "サラダ"], hashtags=("#unofficial_saize_health_navi",))
    assert text.endswith("#unofficial_saize_health_navi")
    assert pt.DISCLAIMER in text
    assert "#" not in build(make_data(), ["パスタ", "サラダ"], hashtags=())


def test_shortening_drops_tip_first_then_keeps_footer():
    data = make_data()
    full = build(data, ["パスタ", "サラダ"])
    tip = pt.choose_tip(make_rec(data, ["パスタ", "サラダ"]), data)
    shorter = build(data, ["パスタ", "サラダ"], max_chars=len(full) - 1)
    assert tip not in shorter
    assert pt.DISCLAIMER in shorter and pt.MEXT_CITATION in shorter
    assert len(shorter) <= len(full) - 1


def test_too_long_raises():
    with pytest.raises(pt.PostTooLongError):
        build(make_data(), ["パスタ", "サラダ"], max_chars=50)


def test_price_line_and_menu_book_source():
    from modules.pricing import PriceTable

    data = make_data()
    prices = PriceTable({"source": {"checked_at": "2099-02-02"},
                         "items": {"パスタ": {"price_tax_included_yen": 320}, "サラダ": {"price_tax_included_yen": 1060}}})
    rec = make_rec(data, ["パスタ", "サラダ"])
    rec.total_price_yen = prices.total(rec.menu_ids).tax_included_yen
    text = pt.build_post_text(rec, data, slot=(11, 0), max_chars=1000, prices=prices)
    assert "💴 合計 1,380円（税込・標準価格）" in text  # 3桁ごとのカンマ
    assert "メニューブック（2099-02-02確認）" in text


def test_menu_line_with_and_without_code():
    from modules.pricing import PriceTable

    prices = PriceTable({"items": {"パスタ": {"code": "2303", "price_tax_included_yen": 320}}})
    assert pt.menu_line("パスタ", "パスタ", prices) == "・**$[fg.color=1f8f4e 2303]** パスタ"
    assert pt.menu_line("サラダ", "サラダ", prices) == "・サラダ"  # 番号が無い品は名前だけ
    assert pt.menu_line("パスタ", "パスタ", None) == "・パスタ"  # 価格表を使わないとき


def test_post_shows_order_codes():
    from modules.pricing import PriceTable

    data = make_data()
    prices = PriceTable({"items": {"パスタ": {"code": "2303", "price_tax_included_yen": 320},
                                   "サラダ": {"code": "1202", "price_tax_included_yen": 370}}})
    rec = make_rec(data, ["パスタ", "サラダ"])
    text = pt.build_post_text(rec, data, slot=(11, 0), max_chars=1000, prices=prices)
    assert "・**$[fg.color=1f8f4e 2303]** パスタ\n・**$[fg.color=1f8f4e 1202]** サラダ" in text


def test_no_price_line_without_total():
    text = build(make_data(), ["パスタ", "サラダ"])
    assert "💴" not in text
    assert "メニューブック" not in text


def test_real_data_posts_fit_in_500_chars():
    """本物のデータ（価格・予算あり）で何回提案しても、500文字に収まる。"""
    from modules.pricing import PriceTable

    data = nu.NutritionData.load()
    prices = PriceTable.load()
    with HistoryStore(":memory:") as h:
        for seed in range(30):
            rec = rc.recommend(data, h, NOW, combo_days=30, staple_days=3, rng=random.Random(seed),
                               prices=prices, budget_yen=1000)
            text = pt.build_post_text(rec, data, slot=(11, 0), max_chars=500,
                                      hashtags=("#unofficial_saize_health_navi",), prices=prices)
            assert len(text) <= 500
            assert "［公式］" in text and "💴 合計" in text
