import random
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from modules import commands as cm
from modules.nutrition import NutritionData
from modules.pricing import PriceTable

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo"))


@pytest.fixture(scope="module")
def ctx():
    return cm.CommandContext(
        data=NutritionData.load(), prices=PriceTable.load(), max_chars=500,
        default_budget_yen=1000, now=NOW, rng=random.Random(0), tips=cm.load_tips(),
    )


# ---------------------------------------------------------------------------
# 読み取り
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,name,arg",
    [
        ("@saize_health_bot おすすめ", "recommend", None),
        ("@saize_health_bot　塩分", "salt", None),            # 全角スペース
        ("@saize_health_bot ＬＤＬ", "ldl", None),           # 全角英字
        ("@saize_health_bot ldl", "ldl", None),
        ("@saize_health_bot 中性脂肪", "tg", None),
        ("@saize_health_bot 予算 800", "budget", "800"),
        ("@saize_health_bot 予算８００円", "budget", "800"),  # 空白なし・全角数字
        ("@saize_health_bot 検索 ミラノ風ドリア", "search", "ミラノ風ドリア"),
        ("@saize_health_bot 豆知識", "tip", None),
        ("@saize_health_bot@mi.lapiskey.xyz ヘルプ", "help", None),  # ホスト付きメンション
        ("おすすめ @saize_health_bot", "recommend", None),          # メンションが後ろ
    ],
)
def test_parse_command(text, name, arg):
    command = cm.parse_command(text)
    assert (command.name, command.arg, command.unknown) == (name, arg, False)


@pytest.mark.parametrize("text", ["@saize_health_bot こんにちは", "@saize_health_bot", "", None])
def test_unknown_or_empty_becomes_help(text):
    command = cm.parse_command(text)
    assert command.name == "help" and command.unknown


# ---------------------------------------------------------------------------
# 返事
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,heading", [
    ("recommend", "🍽 おすすめのサイゼ献立"),
    ("salt", "🧂 塩分を意識したサイゼ献立"),
    ("ldl", "🥗 LDLコレステロールを意識したサイゼ献立"),
    ("tg", "🍃 中性脂肪を意識したサイゼ献立"),
    ("random", "🎲 ランダムなサイゼ献立"),
])
def test_recommend_commands(ctx, name, heading):
    text = cm.build_reply(cm.Command(name), ctx)
    assert text.startswith(heading)
    assert "［公式］" in text and "💴 合計" in text
    assert len(text) <= 500
    assert "#" not in text  # 返信にはハッシュタグを付けない


def test_budget_command(ctx):
    text = cm.build_reply(cm.Command("budget", "700"), ctx)
    assert text.startswith("💴 予算700円以内")
    total = int(text.split("💴 合計 ")[1].split("円")[0].replace(",", ""))
    assert total <= 700


@pytest.mark.parametrize("arg,expected", [
    (None, "金額"), ("たくさん", "金額"), ("100", "範囲"), ("99999", "範囲"),
])
def test_budget_bad_input(ctx, arg, expected):
    assert expected in cm.build_reply(cm.Command("budget", arg), ctx)


def test_budget_too_low_is_explained(ctx):
    assert "見つかりませんでした" in cm.build_reply(cm.Command("budget", "300"), ctx)


def test_search_shows_official_values_and_prices(ctx):
    text = cm.build_reply(cm.Command("search", "ミラノ風ドリア"), ctx)
    # 注文番号（太字・緑の MFM）＋名前＋公式値＋価格
    assert "・**$[fg.color=1f8f4e 2101]** ミラノ風ドリア：556kcal・塩分2.6g［公式］・320円" in text
    # 同じ名前（グランド・ランチ）は1つにまとめる。「半熟卵のミラノ風ドリア」などと区別するため番号の直後で数える
    assert text.count("]** ミラノ風ドリア：") == 1
    assert "［推定］" in text  # ミラノ風ドリアには使える推定値がある
    assert cm.DISCLAIMER in text


def test_search_limits_results(ctx):
    text = cm.build_reply(cm.Command("search", "ピザ"), ctx)
    assert text.count("\n・") <= cm.SEARCH_MAX_RESULTS


@pytest.mark.parametrize("arg,expected", [(None, "料理名を続けて"), ("存在しない料理", "見つかりませんでした")])
def test_search_edge_cases(ctx, arg, expected):
    assert expected in cm.build_reply(cm.Command("search", arg), ctx)


def test_tip_has_source(ctx):
    text = cm.build_reply(cm.Command("tip"), ctx)
    assert text.startswith("💡 栄養豆知識") and "（出典：" in text


def test_every_tip_has_text_and_source():
    for tip in cm.load_tips():
        assert tip["text"] and tip["source"]


def test_help(ctx):
    text = cm.build_reply(cm.Command("help", unknown=True), ctx)
    assert "使い方" in text and cm.DISCLAIMER in text
