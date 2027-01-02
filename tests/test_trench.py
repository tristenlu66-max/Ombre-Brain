"""海沟：日常的路一条都翻不到，两步才打得开 (2027-01-02)。"""

import io
import json
import os
import re
import zipfile

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from dehydrator import Dehydrator
from embedding_engine import EmbeddingEngine
from tests.test_pinned_surfacing import _FakeDecay, live_tools  # noqa: F401
from trench import TTL_SECONDS, TrenchGate

SECRET = "鲸落在一万米的地方"
TITLE = "那年冬天 第三封信"


async def _make(bm, **kw):
    args = dict(content=f"{SECRET}，" + "很长的一段话" * 10, tags=["秘密标签"], importance=9,
                domain=["恋爱"], name=TITLE)
    return await bm.create(**{**args, **kw})


async def _open(tools, query, reason="湍湍问起来了"):
    step1 = await tools.trench(query=query)
    ticket = re.search(r"ticket:(\w+)", step1).group(1)
    return step1, ticket, await tools.trench(ticket=ticket, reason=reason)


@pytest.mark.asyncio
@pytest.mark.parametrize("kw", [{}, {"pinned": True}, {"bucket_type": "feel"},
                                {"bucket_type": "note"}, {"bucket_type": "i"}])
async def test_no_tool_surfaces_it(live_tools, monkeypatch, kw):  # noqa: F811
    tools, bm = live_tools
    monkeypatch.setattr(tools.random, "random", lambda: 0.0)   # 「忽然想起来」必触发
    bid = await _make(bm, **kw)
    other = await bm.create(content="普通的一天", domain=["恋爱"], name="普通桶",
                            links=[{"to": bid, "edge": "extends"}])
    assert SECRET in await tools.breath(bucket_id=bid)         # 下沉前翻得到
    await tools.trace(bid, trench=1)

    outs = {
        "空手": await tools.breath(),
        "关键词": await tools.breath(query=SECRET),
        "标题": await tools.breath(query=TITLE),
        "ID": await tools.breath(bucket_id=bid),
        "ID当关键词": await tools.breath(query=bid),
        "关联": await tools.breath(query="普通的一天"),
        "时间窗": await tools.breath(since="2020-01-01"),
        "重要度": await tools.breath(importance_min=1),
        "feel": await tools.breath(domain="feel"),
        "note": await tools.breath(domain="note"),
        "dream": await tools.dream(),
        "pulse": await tools.pulse(include_archive=True),
        "I": await tools.I(read=True),
        "改": await tools.trace(bid, find_replace="鲸|||鱼"),
        "删": await tools.trace(bid, delete=True),
    }
    for how, out in outs.items():
        assert SECRET not in out and TITLE not in out, how
    assert other in outs["关联"]
    assert "海沟: 1 条" in outs["pulse"]
    assert await bm.get_trench(bid)                            # 没被删掉


@pytest.mark.asyncio
async def test_two_steps_to_open(live_tools, tmp_path):  # noqa: F811
    tools, bm = live_tools
    bid = await _make(bm)
    await tools.trace(bid, trench=1)

    for near in ("第三封信", "那年冬天", SECRET, bid[:11], ""):
        out = await tools.trench(query=near)
        assert "ticket" not in out.replace("传 ticket", "") and TITLE not in out

    for q in (bid, TITLE):
        step1, ticket, body = await _open(tools, q)
        assert TITLE in step1 and SECRET not in step1
        assert SECRET in body
        assert SECRET not in await tools.trench(ticket=ticket, reason="再来")   # 只能用一次

    step1 = await tools.trench(query=bid)
    ticket = re.search(r"ticket:(\w+)", step1).group(1)
    assert SECRET not in await tools.trench(ticket=ticket)                       # 没写理由
    assert SECRET not in await tools.trench(ticket="deadbeef", reason="猜的")

    log = [json.loads(x) for x in (tmp_path / "trench_log.jsonl").read_text("utf-8").splitlines()]
    assert [(e["bucket_id"], e["reason"]) for e in log] == [(bid, "湍湍问起来了")] * 2


def test_ticket_expires(tmp_path):
    now = [0.0]
    gate = TrenchGate(str(tmp_path / "log.jsonl"), clock=lambda: now[0])
    ticket = gate.issue("abc")
    now[0] = TTL_SECONDS - 1
    assert gate.peek(ticket) == "abc"
    now[0] = TTL_SECONDS
    assert gate.peek(ticket) is None


@pytest.mark.asyncio
async def test_raise_needs_opening_and_returns_home(live_tools):  # noqa: F811
    tools, bm = live_tools
    bid = await _make(bm, pinned=True)
    home = (await bm.get(bid))["path"]
    await tools.trace(bid, trench=1)
    assert not os.path.exists(home)

    assert "两步确认" in await tools.trace(bid, trench=0)
    assert await bm.get(bid) is None
    await _open(tools, TITLE)
    assert "已从海沟捞回" in await tools.trace(bid, trench=0)
    back = await bm.get(bid)
    assert back["path"] == home and back["metadata"]["pinned"]
    assert "trench" not in back["metadata"] and "trench_at" not in back["metadata"]

    # 再沉一次，上回的许可不能接着用
    await tools.trace(bid, trench=1)
    assert "两步确认" in await tools.trace(bid, trench=0)


@pytest.mark.asyncio
async def test_sink_reports_feels_and_works_alone(live_tools):  # noqa: F811
    tools, bm = live_tools
    bid = await _make(bm)
    feel = await bm.create(content="我的感受", bucket_type="feel", name="一条feel")
    await bm.add_link(bid, feel, edge="feels")
    assert "什么都没改" in await tools.trace(bid, trench=1, importance=3)
    assert await bm.get(bid)
    assert feel in await tools.trace(bid, trench=1)


@pytest.mark.asyncio
async def test_sink_clears_index_and_summary_cache(live_tools, test_config, monkeypatch):  # noqa: F811
    tools, bm = live_tools
    emb, deh = EmbeddingEngine(test_config), Dehydrator(test_config)
    monkeypatch.setattr(tools, "_embedding_engine", emb)
    monkeypatch.setattr(tools, "_dehydrator", deh)
    bid = await _make(bm)
    content = (await bm.get(bid))["content"]
    emb._store_embedding(bid, [1.0, 0.0])
    deh._set_cached_summary(content, "摘要")
    await tools.trace(bid, trench=1)
    assert await emb.get_embedding(bid) is None
    assert deh._get_cached_summary(content) is None


@pytest.mark.asyncio
async def test_sink_clears_copied_thoughts(live_tools, test_config, monkeypatch):  # noqa: F811
    """2027-01-02 沉第一只真桶时发现：breath 末尾的闪念还挂着它的开头。"""
    from desire_engine import DesireEngine, add_thought
    tools, bm = live_tools
    desire = DesireEngine(test_config)
    monkeypatch.setattr(tools, "_desire_engine", desire)
    content = f"{SECRET}，那时候\n我想你想了很久，写了很长很长的一封信，一直没有寄出去，也没有告诉过任何人。"
    bid = await _make(bm, content=content)
    desire.state["thoughts"] = []
    add_thought(desire.state, content[:48], "attachment", 0.0)
    add_thought(desire.state, "别的桶留下的念头，这一条要留着", "curiosity", 0.0)
    assert SECRET in desire.state_block()
    await tools.trace(bid, trench=1)
    assert [t["text"] for t in desire.state["thoughts"]] == ["别的桶留下的念头，这一条要留着"]
    assert SECRET not in desire.state_block()
    assert SECRET not in DesireEngine(test_config).state_block()   # 存盘的那份也清了


@pytest.fixture
def panel(live_tools, test_config, monkeypatch):  # noqa: F811
    import routes
    tools, bm = live_tools
    monkeypatch.setattr(routes, "_bucket_mgr", bm)
    monkeypatch.setattr(routes, "_decay_engine", _FakeDecay())
    monkeypatch.setattr(routes, "_embedding_engine", EmbeddingEngine(test_config))
    monkeypatch.setattr(routes, "_dehydrator", tools._dehydrator)
    monkeypatch.setattr(routes, "_fire_webhook", tools._fire_webhook)
    monkeypatch.setattr(routes, "_require_auth", lambda _r: None)
    app = Starlette(routes=[
        Route("/buckets", routes.api_buckets), Route("/search", routes.api_search),
        Route("/bucket/{bucket_id}", routes.api_bucket_detail),
        Route("/timeline", routes.api_timeline), Route("/export", routes.api_export_all),
        Route("/restore", routes.api_import_restore, methods=["POST"]),
        Route("/breath-hook", routes.breath_hook), Route("/dream-hook", routes.dream_hook),
        Route("/wakeup", routes.wakeup_hook), Route("/bot-context", routes.bot_context),
        Route("/results", routes.api_import_results), Route("/network", routes.api_network),
    ])
    return tools, bm, TestClient(app)


@pytest.mark.asyncio
async def test_panel_shows_title_and_hides_text(panel):
    tools, bm, web = panel
    bid = await _make(bm)
    await tools.trace(bid, trench=1)
    for url in ("/buckets", "/timeline", f"/search?q={TITLE}", f"/bucket/{bid}"):
        text = web.get(url).text
        assert TITLE in text and SECRET not in text and "秘密标签" not in text, url
    assert SECRET in web.get(f"/bucket/{bid}?expand=1").text
    for url in ("/breath-hook", "/dream-hook", "/wakeup", "/bot-context", "/results", "/network"):
        r = web.get(url)
        assert r.status_code == 200 and SECRET not in r.text and TITLE not in r.text, url


@pytest.mark.asyncio
async def test_export_and_restore_keep_it_down(panel):
    tools, bm, web = panel
    bid = await _make(bm)
    before = web.get("/export").content
    await tools.trace(bid, trench=1)
    after = web.get("/export").content
    assert SECRET in zipfile.ZipFile(io.BytesIO(after)).read(f"dynamic/{bid}.json").decode("utf-8")

    def restore(data):
        r = web.post("/restore", files={"file": ("b.zip", data)})
        assert r.status_code == 200, r.text

    restore(before)                                   # 下沉前的旧备份
    assert await bm.get(bid) is None and await bm.get_trench(bid)
    os.remove((await bm.get_trench(bid))["path"])     # 换一台空机器
    restore(after)
    assert await bm.get(bid) is None and SECRET in (await bm.get_trench(bid))["content"]
