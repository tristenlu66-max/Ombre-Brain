"""feel / note 通道不带关键词也走得通；脱水同时做 (2026-12-30)。"""

import asyncio
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_pinned_surfacing import live_tools  # noqa: F401  (fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,header", [("feel", "=== 你留下的 feel ==="), ("note", "=== 鸿湍的笔记 ===")])
async def test_channel_without_query(live_tools, channel, header):  # noqa: F811
    tools, bm = live_tools
    mine = await bm.create(content="这一条该出来", bucket_type=channel, name="在通道里")
    other = await bm.create(content="普通的一天", domain=["日常"], name="普通桶")
    out = await tools.breath(domain=channel)
    assert header in out
    assert mine in out and "这一条该出来" in out
    assert other not in out


class _SlowDehydrator:
    """每只没见过的桶要等 0.1 秒，记下同时有几只在等。"""

    def __init__(self):
        self.cache, self.now, self.peak, self.calls = {}, 0, 0, 0

    async def dehydrate(self, content, meta=None):
        if content not in self.cache:
            self.calls += 1
            self.now += 1
            self.peak = max(self.peak, self.now)
            await asyncio.sleep(0.1)
            self.now -= 1
            self.cache[content] = content[:20]
        return f"📌 记忆桶: {(meta or {}).get('name', '')}\n{self.cache[content]}"


@pytest.mark.asyncio
async def test_breath_dehydrates_together(live_tools, monkeypatch):  # noqa: F811
    tools, bm = live_tools
    slow = _SlowDehydrator()
    monkeypatch.setattr(tools, "_dehydrator", slow)
    ids = [await bm.create(content=f"第{i}件事" + "长" * 200, domain=["日常"], name=f"桶{i}") for i in range(10)]
    t = time.perf_counter()
    out = await tools.breath()
    took = time.perf_counter() - t
    assert all(i in out for i in ids)
    assert 1 < slow.peak <= tools.WARM_CONCURRENCY
    assert slow.calls == 10          # 每只只脱水一次
    assert took < 0.8                # 一只只排队要 1 秒以上
