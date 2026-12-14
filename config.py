"""アプリ全体の設定を .env / 環境変数から読み込むモジュール。

- トークンなどの秘密情報は repr / str に出さない（ログ流出防止）。
- パスは pathlib で扱い、Windows / Linux の両方で動くようにする。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

_TRUE_VALUES = {"1", "true", "yes", "on"}

DEFAULT_POST_TIMES = "11:00,15:00"
DEFAULT_TIMEZONE = "Asia/Tokyo"
DEFAULT_NO_REPEAT_COMBO_DAYS = 30
DEFAULT_NO_REPEAT_STAPLE_DAYS = 3
DEFAULT_NO_REPEAT_MAIN_DAYS = 2
DEFAULT_POST_MAX_CHARS = 500
# 投稿の公開範囲。"specified"（指名した相手だけ）は相手の指定が要るので Bot の定期投稿では使わない
POST_VISIBILITIES = ("public", "home", "followers")
DEFAULT_POST_VISIBILITY = "public"
DEFAULT_POST_LOCAL_ONLY = True  # True＝連合なし（ほかのサーバーに配送しない）
DEFAULT_POST_BUDGET_YEN = 1000  # 定期投稿の献立の上限（税込）。0 なら上限なし
DEFAULT_POST_HASHTAGS = "#unofficial_saize_health_navi"
# 注文番号の文字色（MFM の fg.color 用。# なし・小文字の16進）。
# ライト（白・明るい灰色）とダーク（黒・暗い灰色）のどの背景でもコントラスト比が3以上になる緑
ORDER_CODE_COLOR = "1f8f4e"

_HASHTAG = re.compile(r"^#[0-9A-Za-z_぀-ヿ一-鿿]+$")


def parse_hashtags(text: str) -> tuple[str, ...]:
    """'#a, #b' や '#a #b' → ('#a', '#b')。空なら () でタグなし。"""
    tags = tuple(t for t in re.split(r"[,\s]+", text.strip()) if t)
    for tag in tags:
        if not _HASHTAG.match(tag):
            raise ValueError(f"POST_HASHTAGS の形式が正しくありません（# から始まる英数字・_・日本語）: {tag!r}")
    return tags


_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+(:\d{1,5})?$")


def parse_host(text: str) -> str:
    """MISSKEY_HOST を確かめる。'misskey.example.com' のようにドメインだけを受け付ける（空欄は未設定）。"""
    host = text.strip()
    if host and not _HOST.match(host):
        raise ValueError(
            f"MISSKEY_HOST はドメインだけを書いてください（https:// や / は不要。例 misskey.example.com）: {host!r}"
        )
    return host.lower()


def parse_visibility(text: str) -> str:
    value = text.strip().lower()
    if value not in POST_VISIBILITIES:
        raise ValueError(f"POST_VISIBILITY は {' / '.join(POST_VISIBILITIES)} のどれかにしてください: {text!r}")
    return value


def _get_non_negative_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    if not value.strip().isdigit():
        raise ValueError(f"環境変数 {name} は0以上の整数で指定してください: {value!r}")
    return int(value)


def parse_post_times(text: str) -> tuple[tuple[int, int], ...]:
    """'11:00,15:00' → ((11, 0), (15, 0))。重複は除き、時刻順に並べる。"""
    times: set[tuple[int, int]] = set()
    for part in filter(None, (p.strip() for p in text.split(","))):
        hour_text, sep, minute_text = part.partition(":")
        if not sep or not hour_text.isdigit() or not minute_text.isdigit() or len(minute_text) != 2:
            raise ValueError(f"POST_TIMES の形式が正しくありません（HH:MM）: {part!r}")
        hour, minute = int(hour_text), int(minute_text)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"POST_TIMES の時刻が範囲外です: {part!r}")
        times.add((hour, minute))
    if not times:
        raise ValueError("POST_TIMES に時刻が1つもありません")
    return tuple(sorted(times))


def _get_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in _TRUE_VALUES


def _get_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"環境変数 {name} は数値で指定してください: {value!r}") from exc


@dataclass(frozen=True)
class Settings:
    misskey_host: str
    # repr=False でトークンが print / ログに出ないようにする
    misskey_token: str = field(repr=False)
    enable_posting: bool
    enable_reply: bool  # メンションへの返信を実際に行うか（false なら表示だけ）
    http_timeout: float
    log_level: str
    db_path: Path
    log_dir: Path
    # おすすめ投稿の時刻（timezone での時刻）。自動投稿は ENABLE_POSTING=true のときのみ
    post_times: tuple[tuple[int, int], ...]
    timezone: str
    # 重複防止：同じ組み合わせ／同じ主食／同じ主菜をおすすめしない日数
    no_repeat_combo_days: int
    no_repeat_staple_days: int
    no_repeat_main_days: int
    # 投稿の公開範囲と、連合なし（localOnly）にするか
    post_visibility: str
    post_local_only: bool
    # 投稿文：最大文字数とハッシュタグ
    post_max_chars: int
    post_hashtags: tuple[str, ...]
    # 定期投稿の献立の予算（税込）。None なら上限なし
    post_budget_yen: int | None

    @property
    def post_times_text(self) -> str:
        return ", ".join(f"{h:02d}:{m:02d}" for h, m in self.post_times)

    @property
    def has_host(self) -> bool:
        # .env.example のままの見本の値は「未設定」として扱う
        return bool(self.misskey_host) and self.misskey_host != "misskey.example.com"

    @property
    def has_token(self) -> bool:
        return bool(self.misskey_token) and self.misskey_token != "your-token-here"


def load_settings(env_file: Path | None = None) -> Settings:
    """設定を読み込む。既に設定済みの環境変数は .env より優先される。"""
    load_dotenv(env_file or BASE_DIR / ".env", override=False)

    db_path = Path(os.getenv("DB_PATH", "database/saize.sqlite3"))
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    return Settings(
        misskey_host=parse_host(os.getenv("MISSKEY_HOST", "")),
        misskey_token=os.getenv("MISSKEY_TOKEN", "").strip(),
        enable_posting=_get_bool("ENABLE_POSTING", False),
        enable_reply=_get_bool("ENABLE_REPLY", False),
        http_timeout=_get_float("HTTP_TIMEOUT", 10.0),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        db_path=db_path,
        log_dir=BASE_DIR / "logs",
        post_times=parse_post_times(os.getenv("POST_TIMES") or DEFAULT_POST_TIMES),
        timezone=(os.getenv("TIMEZONE") or DEFAULT_TIMEZONE).strip(),
        no_repeat_combo_days=_get_non_negative_int("NO_REPEAT_COMBO_DAYS", DEFAULT_NO_REPEAT_COMBO_DAYS),
        no_repeat_staple_days=_get_non_negative_int("NO_REPEAT_STAPLE_DAYS", DEFAULT_NO_REPEAT_STAPLE_DAYS),
        no_repeat_main_days=_get_non_negative_int("NO_REPEAT_MAIN_DAYS", DEFAULT_NO_REPEAT_MAIN_DAYS),
        post_visibility=parse_visibility(os.getenv("POST_VISIBILITY") or DEFAULT_POST_VISIBILITY),
        post_local_only=_get_bool("POST_LOCAL_ONLY", DEFAULT_POST_LOCAL_ONLY),
        post_max_chars=_get_non_negative_int("POST_MAX_CHARS", DEFAULT_POST_MAX_CHARS),
        post_hashtags=parse_hashtags(os.getenv("POST_HASHTAGS", DEFAULT_POST_HASHTAGS)),
        post_budget_yen=_get_non_negative_int("POST_BUDGET_YEN", DEFAULT_POST_BUDGET_YEN) or None,
    )
