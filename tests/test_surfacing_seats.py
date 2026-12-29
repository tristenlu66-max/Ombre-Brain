"""默认 breath 的座位：最近三天、要紧的事、钉选额度 (2026-12-29)。"""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import frontmatter
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import surfacing_seats as seats
from tests.test_pinned_surfacing import live_tools  # noqa: F401  (fixture)
from utils import count_tokens_approx

NOW = datetime(2026, 12, 29, 15, 0)   # UTC，新加坡 23:00


def _b(bid, created=NOW, importance=5, **meta):
    return {"id": bid, "content": bid, "metadata": {
        "id": bid, "name": bid, "importance": importance, "tags": [], "domain": ["恋爱"],
        "created": created.isoformat(), **meta,
    }}


def test_day_turns_over_at_5am_singapore():
    one_am = datetime(2026, 12, 27, 17, 14)            # 新加坡 12/28 01:14
    assert seats.days_ago({"created": one_am.isoformat()}, NOW) == 2      # 算 12/27
    six_am = datetime(2026, 12, 27, 22, 0)             # 新加坡 12/28 06:00
    assert seats.days_ago({"created": six_am.isoformat()}, NOW) == 1


def test_three_days_take_turns_and_newest_sits_first():
    today = [_b(f"t{i}", NOW - timedelta(hours=i), importance=9) for i in range(1, 5)]
    newest = _b("newest", NOW, importance=3)
    yday = [_b("y_small", NOW - timedelta(days=1), 5), _b("y_big", NOW - timedelta(days=1, hours=3), 9)]
    before = [_b("b1", NOW - timedelta(days=2), 7)]
    old = _b("old", NOW - timedelta(days=3), 10)
    got = [(b["id"], d) for b, d in seats.pick_recent(today + yday + before + [old, newest], NOW)]
    assert got[:4] == [("newest", "今天"), ("y_big", "昨天"), ("b1", "前天"), ("t1", "今天")]
    assert "old" not in [i for i, _ in got]
    assert len(got) == 8


def test_wander_and_empty_are_not_recent():
    assert seats.pick_recent([], NOW) == []
    assert seats.pick_recent([_b("w", domain=["wander"])], NOW) == []


def test_important_longest_unseen_first_and_first_seat_is_top_tier():
    pool = [
        _b("eight_never", importance=8),
        _b("nine_seen", importance=9, last_hit_at="2026-12-01T00:00:00"),
        _b("ten_recently", importance=10, last_hit_at="2026-12-28T00:00:00"),
        _b("eight_seen", importance=8, last_hit_at="2026-11-01T00:00:00"),
        _b("seven", importance=7),
    ]
    assert [b["id"] for b in seats.pick_important(pool, set())] == ["nine_seen", "eight_never", "eight_seen"]
    assert [b["id"] for b in seats.pick_important(pool, {"nine_seen"}, 1)] == ["ten_recently"]
    assert seats.pick_important(pool, set(), 0) == []


def test_trim_only_cuts_the_tail():
    text = "早安。" * 500
    out = seats.trim_to_tokens(text, 300)
    assert count_tokens_approx(out) <= 300
    assert text.startswith(out[:-len(seats.TRIM_MARK)])
    assert seats.trim_to_tokens("短", 300) == "短"


def test_pinned_quota_l1_and_the_rest_do_not_squeeze_each_other():
    cards = [(f"规矩{i}" + "字" * 500, f"l1_{i}", True) for i in range(7)]
    cards += [("长" * 900, f"l2_{i}", False) for i in range(6)]
    texts, ids, used = seats.fit_pinned(cards, 12000)
    assert [i for i in ids if i.startswith("l1")] == [f"l1_{i}" for i in range(7)]
    assert texts[0] == cards[0][0]                      # L1 一字不改
    assert len([i for i in ids if i.startswith("l2")]) == 2
    assert used == sum(count_tokens_approx(t) for t in texts) <= 9000


async def _put(bm, name, days=0.0, importance=5, size=300, **kw):
    bid = await bm.create(content=name + "。" + "事" * size, tags=[], importance=importance,
                          domain=["恋爱"], name=name, **kw)
    path = bm._find_bucket_file(bid)
    post = frontmatter.load(path)
    # 用正午附近的时间，免得测试跑在换日点上
    now = datetime.utcnow()
    logical = (now + timedelta(hours=3)).date() - timedelta(days=int(days))
    if days:
        post["created"] = datetime(logical.year, logical.month, logical.day, 4).isoformat()
    with open(path, "w", encoding="utf-8") as f:
        f.write(frontmatter.dumps(post))
    return bid


@pytest.mark.asyncio
async def test_breath_shows_all_three_days_and_important(live_tools):  # noqa: F811
    tools, bm = live_tools
    for i in range(7):
        await bm.create(content="规矩" + "字" * 500, tags=[], domain=["自省"], name=f"规矩{i}",
                        bucket_type="permanent", pinned=True)
        await bm.update([b["id"] for b in await bm.list_all() if b["metadata"]["name"] == f"规矩{i}"][0], pin_level=1)
    today = [await _put(bm, f"今天{i}", 0, 6, 2000) for i in range(6)]
    yday = await _put(bm, "昨天的事", 1, 9, 2000)
    before = await _put(bm, "前天的事", 2, 9, 2000)
    top = await _put(bm, "很久以前要紧", 60, 10)
    for i in range(30):
        await _put(bm, f"旧{i}", 40)

    out = await tools.breath()
    body = out.split("（没展开的")[0]
    assert all(f"规矩{i}" in body for i in range(7))
    assert f"[🕐 昨天] [bucket_id:{yday}]" in body
    assert f"[🕐 前天] [bucket_id:{before}]" in body
    assert any(f"[🕐 今天] [bucket_id:{t}]" in body for t in today)
    assert f"[重要:10] [bucket_id:{top}]" in body
    assert all(t in out for t in today)                 # 没坐上的也在目录里


@pytest.mark.asyncio
async def test_breath_respects_max_results(live_tools):  # noqa: F811
    tools, bm = live_tools
    for i in range(6):
        await _put(bm, f"新{i}", 0, 5, 20)
        await _put(bm, f"重{i}", 50, 9, 20)
    out = await tools.breath(max_results=4)
    body = out.split("=== 最近三天（没展开的")[0]
    assert body.count("[重要:") == 1
    assert body.count("[bucket_id:") == 4
