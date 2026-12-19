# hold 的 domain 不能被自动打标覆盖（tides 区写不进去那次）
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import tools


def test_explicit_domain_wins():
    assert tools.resolve_hold_domain(["恋爱", "心理"], "tides,after") == ["tides", "after"]


def test_explicit_domain_trims_and_dedups():
    assert tools.resolve_hold_domain(["x"], " tides , after,tides,") == ["tides", "after"]


def test_auto_domain_when_not_passed():
    assert tools.resolve_hold_domain(["人际", "内心"], "") == ["人际", "内心"]
    assert tools.resolve_hold_domain([], "") == ["未分类"]


@pytest.fixture
def fake_env(monkeypatch):
    mgr = MagicMock()
    mgr.create = AsyncMock(return_value="abc123def456")
    deh = MagicMock()
    deh.analyze = AsyncMock(return_value={
        "domain": ["恋爱", "心理"], "valence": 0.9, "arousal": 0.9,
        "tags": ["自动"], "suggested_name": "",
    })
    eng = MagicMock(generate_and_store=AsyncMock())
    decay = MagicMock(ensure_started=AsyncMock())
    desire = MagicMock(ensure_started=AsyncMock())
    monkeypatch.setattr(tools, "_bucket_mgr", mgr)
    monkeypatch.setattr(tools, "_dehydrator", deh)
    monkeypatch.setattr(tools, "_embedding_engine", eng)
    monkeypatch.setattr(tools, "_decay_engine", decay)
    monkeypatch.setattr(tools, "_desire_engine", desire)
    monkeypatch.setattr(tools, "_config", {"merge_threshold": 75})
    monkeypatch.setenv("GROW_AUTO_MERGE", "false")
    return mgr


@pytest.mark.parametrize("pinned", [False, True])
def test_hold_writes_passed_domain(fake_env, pinned):
    out = asyncio.run(tools.hold(content="测试", tags="tides,after",
                                 domain="tides,after", name="t", pinned=pinned))
    kw = fake_env.create.call_args.kwargs
    assert kw["domain"] == ["tides", "after"]
    assert "tides" in kw["tags"] and "after" in kw["tags"]   # 传入的 tags 也保留
    assert "tides,after" in out


def test_hold_without_domain_uses_auto(fake_env):
    asyncio.run(tools.hold(content="测试", name="t"))
    assert fake_env.create.call_args.kwargs["domain"] == ["恋爱", "心理"]


def test_bottle_still_injects_its_domain(fake_env):
    asyncio.run(tools.hold(content="hän给我煮了面", domain="日常", bottle=True, name="t"))
    d = fake_env.create.call_args.kwargs["domain"]
    assert d[0] == tools.BOTTLE_DOMAIN and "日常" in d
