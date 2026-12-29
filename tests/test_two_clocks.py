"""两只钟、重要的忘得慢、归档也搜得到 (2026-12-30)。"""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import frontmatter
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from decay_engine import DecayEngine
from tests.test_pinned_surfacing import live_tools  # noqa: F401  (fixture)


def _meta(created_days, active_days=None, importance=5, **kw):
    now = datetime.now()
    active = created_days if active_days is None else active_days
    return {"type": "dynamic", "importance": importance, "arousal": 0.5, "activation_count": 1,
            "created": (now - timedelta(days=created_days)).isoformat(),
            "last_active": (now - timedelta(days=active)).isoformat(), **kw}


def test_old_bucket_searched_today_does_not_jump_the_queue():
    e = DecayEngine({}, None)
    old_hot = _meta(220, 0, importance=8, activation_count=40)
    last_week = _meta(7, importance=6)
    assert e.calculate_score(old_hot) > e.calculate_score(last_week)      # 旧毛病
    assert e.surfacing_score(old_hot) < e.surfacing_score(last_week)
    assert e.calculate_score(old_hot) > e.threshold                       # 常翻的不会被归档


def test_activation_counts_but_is_capped():
    e = DecayEngine({}, None)
    s = [e.surfacing_score(_meta(7, activation_count=n)) for n in (1, 10, 200)]
    assert s[0] < s[1] == s[2]


async def _aged(bm, importance, days):
    bid = await bm.create(content="旧事", domain=["日常"], importance=importance, name=f"重{importance}放了{days}天")
    path = bm._find_bucket_file(bid)
    post = frontmatter.load(path)
    post["created"] = post["last_active"] = (datetime.now() - timedelta(days=days)).isoformat()
    with open(path, "w", encoding="utf-8") as f:
        f.write(frontmatter.dumps(post))
    return bid


@pytest.mark.asyncio
async def test_important_buckets_stay_longer(bucket_mgr):
    seven = await _aged(bucket_mgr, 7, 100)
    eight = await _aged(bucket_mgr, 8, 100)
    eight_old = await _aged(bucket_mgr, 8, 160)
    nine = await _aged(bucket_mgr, 9, 1000)
    await DecayEngine({}, bucket_mgr).run_decay_cycle()
    alive = {b["id"] for b in await bucket_mgr.list_all()}
    assert alive == {eight, nine}
    assert {seven, eight_old} <= {b["id"] for b in await bucket_mgr.list_all(include_archive=True)}


@pytest.mark.asyncio
async def test_touch_leaves_neighbours_alone(bucket_mgr):
    ids = [await bucket_mgr.create(content=f"事{i}", domain=["日常"]) for i in range(4)]
    await bucket_mgr.touch(ids[0])
    counts = {b["id"]: b["metadata"]["activation_count"] for b in await bucket_mgr.list_all()}
    assert counts == {ids[0]: 1, ids[1]: 0, ids[2]: 0, ids[3]: 0}


@pytest.mark.asyncio
async def test_breath_search_reaches_archive(live_tools):  # noqa: F811
    tools, bm = live_tools
    gone = await bm.create(content="那天在开罗看见的猫", tags=["开罗的猫"], domain=["旅行"], name="开罗的猫", importance=8)
    await bm.archive(gone)
    here = await bm.create(content="又说起开罗的猫", tags=["开罗的猫"], domain=["旅行"], name="开罗的猫", importance=8)
    out = await tools.breath(query="开罗的猫")
    assert f"🗄️归档 [bucket_id:{gone}]" in out
    assert out.index(here) < out.index(gone)
    assert (await bm.get(gone))["metadata"]["activation_count"] == 0
    assert gone not in {b["id"] for b in await bm.search("开罗的猫")}     # 合并等其他用法不碰归档


@pytest.mark.asyncio
async def test_literal_match_survives_vector_prefilter(bucket_mgr):
    hit = await bucket_mgr.create(content="关于罗布斯塔的一段", tags=["罗布斯塔"], domain=["咖啡"], name="罗布斯塔", importance=8)
    other = await bucket_mgr.create(content="别的", domain=["日常"], name="别的")

    class _Vec:
        enabled = True

        async def search_similar(self, *_a, **_k):
            return [(other, 0.9)]

    bucket_mgr.embedding_engine = _Vec()
    assert hit in {b["id"] for b in await bucket_mgr.search("罗布斯塔")}
