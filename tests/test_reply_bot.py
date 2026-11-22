"""返信の流れのテスト。Misskey は「にせのクライアント」に置き換える。"""

import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from database.database import ReplyStore
from modules import misskey as mk
from modules import reply_bot as rb
from modules.commands import CommandContext, load_tips
from modules.nutrition import NutritionData
from modules.pricing import PriceTable

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
ME = "bot-id"


def note(note_id, text="@saize_health_bot おすすめ", *, user_id="u1", username="alice", host=None,
         is_bot=False, visibility="public", minutes_ago=1):
    created = (NOW - timedelta(minutes=minutes_ago)).astimezone(timezone.utc)
    return {
        "id": note_id, "text": text, "userId": user_id, "visibility": visibility,
        "createdAt": created.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "user": {"id": user_id, "username": username, "host": host, "isBot": is_bot},
    }


class FakeMisskey:
    def __init__(self, mentions=(), errors=()):
        self.mentions = list(mentions)  # 古い順
        self.errors = list(errors)
        self.created: list[dict] = []
        self.mention_calls: list[dict] = []

    def get_me(self):
        return {"id": ME, "username": "saize_health_bot"}

    def get_mentions(self, *, since_id=None, since_date_ms=None, limit=100):
        self.mention_calls.append({"since_id": since_id, "since_date_ms": since_date_ms, "limit": limit})
        if since_id:
            ids = [m["id"] for m in self.mentions]
            return self.mentions[ids.index(since_id) + 1:][:limit] if since_id in ids else []
        if since_date_ms is not None:
            return [m for m in self.mentions
                    if datetime.fromisoformat(m["createdAt"].replace("Z", "+00:00")).timestamp() * 1000 > since_date_ms]
        return list(reversed(self.mentions))[:limit]  # 新しい順

    def create_note(self, text, *, visibility, local_only, reply_id=None, visible_user_ids=None):
        if self.errors:
            raise self.errors.pop(0)
        self.created.append({"text": text, "visibility": visibility, "local_only": local_only,
                             "reply_id": reply_id, "visible_user_ids": visible_user_ids})
        return {"id": f"r{len(self.created)}"}


@pytest.fixture(scope="module")
def shared():
    return NutritionData.load(), PriceTable.load(), load_tips()


@pytest.fixture
def make_context(shared):
    data, prices, tips = shared
    return lambda: CommandContext(data=data, prices=prices, max_chars=500, default_budget_yen=1000,
                                  now=NOW, rng=random.Random(0), tips=tips)


@pytest.fixture
def store():
    s = ReplyStore(":memory:")
    # 初期化済み（3時間前から）の状態にしておく。古いメンションを飛ばす処理も試せるように1時間より前にする
    s.set_state(rb.INITIALIZED_AT_KEY, str(int((NOW - timedelta(hours=3)).timestamp() * 1000)))
    yield s
    s.conn.close()


def run(client, store, make_context, dry_run=False):
    return rb.run_replies(client, store, make_context, NOW, dry_run=dry_run)


# ---------------------------------------------------------------------------


def test_first_run_only_initializes(make_context):
    with ReplyStore(":memory:") as s:
        client = FakeMisskey([note("n1")])
        result = run(client, s, make_context)
        assert result.initialized and client.created == []
        assert s.get_state(rb.INITIALIZED_AT_KEY) is not None
        assert client.mention_calls == []  # 過去のメンションは取りにも行かない


def test_replies_and_records(store, make_context):
    client = FakeMisskey([note("n1"), note("n2", "@saize_health_bot 塩分", user_id="u2")])
    result = run(client, store, make_context)
    assert result.replied == 2
    assert [c["reply_id"] for c in client.created] == ["n1", "n2"]
    assert all(c["local_only"] is True and c["visibility"] == "home" for c in client.created)
    assert client.created[1]["text"].startswith("🧂 塩分を意識した")
    assert store.get_state(rb.LAST_MENTION_KEY) == "n2"


def test_second_run_continues_from_last_id(store, make_context):
    client = FakeMisskey([note("n1")])
    run(client, store, make_context)
    client.mentions.append(note("n2"))
    run(client, store, make_context)
    assert [c["reply_id"] for c in client.created] == ["n1", "n2"]
    assert client.mention_calls[-1]["since_id"] == "n1"


def test_same_mention_is_never_replied_twice(store, make_context):
    client = FakeMisskey([note("n1")])
    run(client, store, make_context)
    # 読んだ位置の記録が消えて、同じメンションをもう一度取得してしまっても
    store.conn.execute("DELETE FROM bot_state WHERE key = ?", (rb.LAST_MENTION_KEY,))
    run(client, store, make_context)
    assert len(client.created) == 1


@pytest.mark.parametrize("bad_note,reason", [
    (note("n1", user_id=ME), "自分のノート"),
    (note("n1", is_bot=True), "Botアカウント"),
    (note("n1", host="misskey.io"), "ほかのサーバーのユーザー"),
    (note("n1", minutes_ago=61), "1時間より古いメンション"),
])
def test_skipped_notes(store, make_context, bad_note, reason):
    client = FakeMisskey([bad_note])
    result = run(client, store, make_context)
    assert client.created == []
    assert result.skipped == [("n1", reason)]
    assert store.get_state(rb.LAST_MENTION_KEY) == "n1"  # 飛ばしても先へ進む


def test_per_user_limit(store, make_context):
    client = FakeMisskey([note(f"n{i}") for i in range(5)])  # 同じ人から5件
    result = run(client, store, make_context)
    assert result.replied == rb.PER_USER_LIMIT
    assert len(result.skipped) == 5 - rb.PER_USER_LIMIT


def test_max_replies_per_run(store, make_context, monkeypatch):
    monkeypatch.setattr(rb, "MAX_REPLIES_PER_RUN", 2)
    client = FakeMisskey([note(f"n{i}", user_id=f"u{i}") for i in range(4)])
    run(client, store, make_context)
    assert len(client.created) == 2
    assert store.get_state(rb.LAST_MENTION_KEY) == "n1"  # 残りは次の実行で
    run(client, store, make_context)
    assert len(client.created) == 4


@pytest.mark.parametrize("visibility,expected,ids", [
    ("public", "home", None), ("home", "home", None), ("followers", "followers", None), ("specified", "specified", ["u1"]),
])
def test_reply_visibility(store, make_context, visibility, expected, ids):
    client = FakeMisskey([note("n1", visibility=visibility)])
    run(client, store, make_context)
    assert client.created[0]["visibility"] == expected
    assert client.created[0]["visible_user_ids"] == ids


def test_temporary_error_stops_without_advancing(store, make_context):
    client = FakeMisskey([note("n1"), note("n2", user_id="u2")], errors=[mk.MisskeyError("HTTP 502", status=502)])
    result = run(client, store, make_context)
    assert result.replied == 0
    assert store.get_state(rb.LAST_MENTION_KEY) is None  # 次の実行で n1 からやり直す
    run(client, store, make_context)
    assert [c["reply_id"] for c in client.created] == ["n1", "n2"]


def test_unrepliable_note_is_skipped(store, make_context):
    client = FakeMisskey([note("n1"), note("n2", user_id="u2")],
                         errors=[mk.MisskeyError("CANNOT_REPLY_TO_INVISIBLE_NOTE", status=400)])
    result = run(client, store, make_context)
    assert result.skipped == [("n1", "返信エラー 400")]
    assert [c["reply_id"] for c in client.created] == ["n2"]


def test_auth_error_stops_everything(store, make_context):
    client = FakeMisskey([note("n1")], errors=[mk.AuthenticationError("HTTP 401", status=401)])
    with pytest.raises(mk.AuthenticationError):
        run(client, store, make_context)


def test_dry_run_writes_nothing(make_context):
    with ReplyStore(":memory:") as s:
        client = FakeMisskey([note("n1"), note("n2", "@saize_health_bot 豆知識", user_id="u2")])
        result = run(client, s, make_context, dry_run=True)
        assert client.created == []
        assert len(result.previews) == 2 and "豆知識" in result.previews[1]
        assert s.get_state(rb.LAST_MENTION_KEY) is None and s.get_state(rb.INITIALIZED_AT_KEY) is None
