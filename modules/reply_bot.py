"""メンションへの返信（Phase 5 コマンド応答）。

1回の実行で「前回の続きから新しいメンションを取得 → コマンドに返信 → 記録」を行って終わる。
systemd タイマーから1分ごとに呼ぶ想定。

安全のための決まり:
- Bot・自分自身・ほかのサーバーのユーザーには返信しない
- 同じメンションには1回だけ（返信済みのノートIDを記録）
- 同じ人には10分に3回まで、1回の実行では最大20件まで
- 1時間より古いメンションには返信しない
- 初めての実行では過去のメンションに返信せず、その時刻を記録するだけ
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from database.database import ReplyStore
from modules.commands import Command, CommandContext, build_reply, parse_command
from modules.misskey import AuthenticationError, MisskeyClient, MisskeyError, PermissionDeniedError

logger = logging.getLogger("saize_bot")

LAST_MENTION_KEY = "last_mention_id"
INITIALIZED_AT_KEY = "reply_initialized_at_ms"
MAX_REPLIES_PER_RUN = 20
PER_USER_LIMIT = 3
PER_USER_WINDOW = timedelta(minutes=10)
MAX_MENTION_AGE = timedelta(hours=1)
DRY_RUN_PREVIEW_COUNT = 5


@dataclass
class RunResult:
    replied: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (ノートID, 理由)
    previews: list[str] = field(default_factory=list)  # お試し運転で表示した返信
    initialized: bool = False


def parse_created_at(note: dict[str, Any]) -> datetime:
    # Misskey の createdAt は "2026-11-22T01:02:03.456Z" の形（末尾の Z は UTC の意味）
    return datetime.fromisoformat(note["createdAt"].replace("Z", "+00:00"))


def reply_visibility(note: dict[str, Any]) -> tuple[str, list[str] | None]:
    """返信の公開範囲。公開・ホームのメンションにはホームで、フォロワー・指定は同じ範囲で返す。"""
    visibility = note.get("visibility")
    if visibility == "specified":
        return "specified", [note["userId"]]
    if visibility == "followers":
        return "followers", None
    return "home", None


def skip_reason(note: dict[str, Any], me_id: str, store: ReplyStore, now: datetime) -> str | None:
    """返信しない理由（返信してよければ None）。"""
    user = note.get("user") or {}
    if note.get("userId") == me_id:
        return "自分のノート"
    if user.get("isBot"):
        return "Botアカウント"
    if user.get("host"):
        return "ほかのサーバーのユーザー"
    if store.is_handled(note["id"]):
        return "処理済み"
    if now - parse_created_at(note) > MAX_MENTION_AGE:
        return "1時間より古いメンション"
    if store.replies_to_user_since(note["userId"], now - PER_USER_WINDOW) >= PER_USER_LIMIT:
        return "同じ人への返信の回数制限"
    return None


def run_replies(
    client: MisskeyClient,
    store: ReplyStore,
    make_context: Callable[[], CommandContext],
    now: datetime,
    *,
    dry_run: bool,
) -> RunResult:
    result = RunResult()
    me_id = client.get_me()["id"]
    last_id = store.get_state(LAST_MENTION_KEY)
    initialized_at = store.get_state(INITIALIZED_AT_KEY)

    if dry_run and last_id is None and initialized_at is None:
        # お試し運転で、まだ一度も本番で動かしていない：最新の数件で返信の文を見せるだけ
        mentions = list(reversed(client.get_mentions(limit=DRY_RUN_PREVIEW_COUNT)))
    elif last_id is None and initialized_at is None:
        # 初めての本番実行：過去のメンションには返信せず、今の時刻を記録して終わる
        store.set_state(INITIALIZED_AT_KEY, str(int(now.timestamp() * 1000)))
        logger.info("返信機能を初期化しました（これより前のメンションには返信しません）")
        result.initialized = True
        return result
    elif last_id:
        mentions = client.get_mentions(since_id=last_id)
    else:
        mentions = client.get_mentions(since_date_ms=int(initialized_at))

    for note in mentions:
        if result.replied >= MAX_REPLIES_PER_RUN:
            break  # 残りは次の実行で（読んだ位置を進めていないので取りこぼさない）

        reason = skip_reason(note, me_id, store, now)
        if reason and not dry_run:
            result.skipped.append((note["id"], reason))
            if reason != "処理済み":
                store.mark_handled(note["id"], note["userId"], now, "skipped")
            store.set_state(LAST_MENTION_KEY, note["id"])
            continue

        command: Command = parse_command(note.get("text"))
        text = build_reply(command, make_context())
        visibility, visible_user_ids = reply_visibility(note)

        if dry_run:
            head = f"（返信しない理由：{reason}）" if reason else f"→ 返信（{visibility}）"
            result.previews.append(f"■ @{(note.get('user') or {}).get('username')}「{note.get('text')}」{head}\n{text}")
            continue

        try:
            client.create_note(
                text, visibility=visibility, local_only=True,
                reply_id=note["id"], visible_user_ids=visible_user_ids,
            )
        except (AuthenticationError, PermissionDeniedError):
            raise  # トークンの問題。続けても同じなので、実行全体を止める
        except MisskeyError as exc:
            if exc.status is not None and 400 <= exc.status < 500 and exc.status != 429:
                # 返信できないノート（見えなくなった等）。何度やっても同じなので、飛ばして先へ進む
                logger.warning("返信できないため飛ばします（%s）: %s", note["id"], exc)
                store.mark_handled(note["id"], note["userId"], now, "skipped")
                store.set_state(LAST_MENTION_KEY, note["id"])
                result.skipped.append((note["id"], f"返信エラー {exc.status}"))
                continue
            # 一時的な失敗：読んだ位置を進めずに終わり、次の実行でやり直す
            logger.error("返信に失敗しました。次の実行でやり直します: %s", exc)
            break

        store.mark_handled(note["id"], note["userId"], now, "replied")
        store.set_state(LAST_MENTION_KEY, note["id"])
        result.replied += 1
        logger.info("返信しました: %s（コマンド %s）", note["id"], command.name)

    return result
