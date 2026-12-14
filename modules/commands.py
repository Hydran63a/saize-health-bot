"""メンションのコマンドを読み取り、返信の文章を作る（Phase 5 コマンド応答）。

「何を返すか」だけを担当し、Misskey との通信はしない（通信は reply_bot.py）。
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from database.database import HistoryStore
from modules.nutrition import NutritionData
from modules.post_text import DISCLAIMER, build_post_text, menu_line
from modules.pricing import PriceTable
from modules.recommendation import (
    PATTERN_BALANCE,
    PATTERN_LDL,
    PATTERN_RANDOM,
    PATTERN_SALT,
    PATTERN_TG,
    BudgetTooLowError,
    recommend,
)

BASE_DIR = Path(__file__).resolve().parent.parent
TIPS_JSON = BASE_DIR / "data" / "tips.json"

BUDGET_MIN_YEN = 300
BUDGET_MAX_YEN = 5000
SEARCH_MAX_RESULTS = 5

# 書き方（小文字・NFKC 正規化後） → コマンド名
ALIASES = {
    "おすすめ": "recommend", "オススメ": "recommend", "recommend": "recommend",
    "塩分": "salt", "減塩": "salt",
    "ldl": "ldl", "コレステロール": "ldl",
    "中性脂肪": "tg", "tg": "tg",
    "ランダム": "random", "random": "random",
    "予算": "budget",
    "検索": "search", "メニュー検索": "search", "search": "search",
    "豆知識": "tip", "栄養豆知識": "tip", "tip": "tip",
    "ヘルプ": "help", "help": "help", "使い方": "help",
}

# おすすめ系のコマンド → （おすすめの種類, 見出し）
RECOMMEND_COMMANDS = {
    "recommend": (PATTERN_BALANCE, "🍽 おすすめのサイゼ献立"),
    "salt": (PATTERN_SALT, "🧂 塩分を意識したサイゼ献立"),
    "ldl": (PATTERN_LDL, "🥗 LDLコレステロールを意識したサイゼ献立"),
    "tg": (PATTERN_TG, "🍃 中性脂肪を意識したサイゼ献立"),
    "random": (PATTERN_RANDOM, "🎲 ランダムなサイゼ献立"),
}

HELP_TEXT = """📖 使い方（メンションで送ってください）
・おすすめ：バランスのよい献立
・塩分／LDL／中性脂肪：目的別の献立
・予算 800：予算内の献立（税込）
・ランダム：自由に選んだ献立
・検索 ドリア：料理の栄養と価格
・豆知識：栄養の豆知識
""" + DISCLAIMER

_MENTION = re.compile(r"@[A-Za-z0-9_]+(?:@[A-Za-z0-9.\-]+)?")
_BUDGET_INLINE = re.compile(r"^予算(\d+)円?$")


@dataclass
class Command:
    name: str  # recommend / salt / ldl / tg / random / budget / search / tip / help
    arg: str | None = None
    unknown: bool = False  # 分からない言葉だったので help にした


def normalize(text: str) -> str:
    """全角英数字を半角にするなど、表記ゆれをそろえる（NFKC 正規化）。"""
    return unicodedata.normalize("NFKC", text)


def parse_command(text: str | None) -> Command:
    """メンションの本文からコマンドを読み取る。@メンション部分は無視する。"""
    body = _MENTION.sub(" ", normalize(text or "")).strip()
    if not body:
        return Command("help", unknown=True)
    head, _, rest = body.partition(" ")
    rest = rest.strip() or None

    inline = _BUDGET_INLINE.match(head)  # 「予算800」のように空白なしで書かれた場合
    if inline:
        return Command("budget", inline.group(1))
    name = ALIASES.get(head.lower())
    if name is None:
        return Command("help", unknown=True)
    return Command(name, rest)


@dataclass
class CommandContext:
    data: NutritionData
    prices: PriceTable
    max_chars: int
    default_budget_yen: int | None
    now: datetime
    rng: random.Random = field(default_factory=random.Random)
    tips: list[dict[str, Any]] = field(default_factory=list)


def load_tips(path: Path = TIPS_JSON) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["tips"]


# ---------------------------------------------------------------------------
# 各コマンドの返事
# ---------------------------------------------------------------------------


def reply_recommend(ctx: CommandContext, pattern: str, heading: str, budget_yen: int | None) -> str:
    # コマンドへの返信は、定期投稿の重複防止の履歴を使わない（メモリ上の空の履歴で選ぶ）
    with HistoryStore(":memory:") as history:
        try:
            rec = recommend(
                ctx.data, history, ctx.now,
                combo_days=0, staple_days=0, main_days=0,
                rng=ctx.rng, prices=ctx.prices, budget_yen=budget_yen, pattern=pattern,
            )
        except BudgetTooLowError:
            return f"税込{budget_yen}円以内の組み合わせが見つかりませんでした。もう少し上げてみてください（例：予算 800）"
    return build_post_text(rec, ctx.data, slot=None, max_chars=ctx.max_chars, prices=ctx.prices, heading_text=heading)


def reply_budget(ctx: CommandContext, arg: str | None) -> str:
    if not arg or not normalize(arg).rstrip("円").isdigit():
        return f"予算は金額（税込・円）で書いてください。例：予算 800（{BUDGET_MIN_YEN}〜{BUDGET_MAX_YEN}円）"
    budget = int(normalize(arg).rstrip("円"))
    if not BUDGET_MIN_YEN <= budget <= BUDGET_MAX_YEN:
        return f"予算は {BUDGET_MIN_YEN}〜{BUDGET_MAX_YEN}円 の範囲で書いてください。例：予算 800"
    return reply_recommend(ctx, PATTERN_BALANCE, f"💴 予算{budget:,}円以内のサイゼ献立", budget)


def search_menu(ctx: CommandContext, query: str) -> list[str]:
    """名前に query を含む料理のID。今のグランドメニューにある（価格のある）料理を先に、同じ名前は1つにまとめる。"""
    q = normalize(query).strip()
    hits = [m for m, item in ctx.data.items.items() if q in normalize(item["name"])]
    hits.sort(key=lambda m: (not ctx.prices.has_price(m), ctx.data.items[m]["source_row"]))
    seen: set[str] = set()
    unique = []
    for m in hits:
        name = ctx.data.items[m]["name"]
        if name not in seen:
            seen.add(name)
            unique.append(m)
    return unique


def reply_search(ctx: CommandContext, query: str | None) -> str:
    if not query:
        return "料理名を続けて書いてください。例：検索 ドリア"
    hits = search_menu(ctx, query)
    if not hits:
        return f"「{query}」を含む料理は見つかりませんでした。"

    lines = [f"🔍「{query}」の検索結果"]
    used_estimate = False
    for m in hits[:SEARCH_MAX_RESULTS]:
        item = ctx.data.items[m]
        n = item["nutrition"]
        kcal, salt = n["calories"]["value"], n["salt"]["value"]
        price = ctx.prices.tax_included(m)
        price_text = f"{price:,}円" if price is not None else "価格未登録"
        lines.append(f"{menu_line(m, item['name'], ctx.prices)}：{kcal}kcal・塩分{salt}g［公式］・{price_text}")
        est = ctx.data.usable_estimate(m)
        if est:
            sat, fib = est["nutrients"]["saturated_fat"]["value"], est["nutrients"]["dietary_fiber"]["value"]
            parts = [f"飽和脂肪酸{sat}g" if sat is not None else None, f"食物繊維{fib}g" if fib is not None else None]
            parts = [p for p in parts if p]
            if parts:
                lines.append(f"　{'・'.join(parts)}［推定］")
                used_estimate = True
    if len(hits) > SEARCH_MAX_RESULTS:
        lines.append(f"（ほか{len(hits) - SEARCH_MAX_RESULTS}件）")
    lines.append("")
    lines.append(DISCLAIMER + ("［推定］は材料を仮定した計算値です。" if used_estimate else ""))
    return "\n".join(lines)


def reply_tip(ctx: CommandContext) -> str:
    if not ctx.tips:
        return "豆知識はまだ用意されていません。"
    tip = ctx.rng.choice(ctx.tips)
    return f"💡 栄養豆知識\n{tip['text']}\n（出典：{tip['source']}）"


def build_reply(command: Command, ctx: CommandContext) -> str:
    if command.name in RECOMMEND_COMMANDS:
        pattern, heading = RECOMMEND_COMMANDS[command.name]
        return reply_recommend(ctx, pattern, heading, ctx.default_budget_yen)
    if command.name == "budget":
        return reply_budget(ctx, command.arg)
    if command.name == "search":
        return reply_search(ctx, command.arg)
    if command.name == "tip":
        return reply_tip(ctx)
    return HELP_TEXT
