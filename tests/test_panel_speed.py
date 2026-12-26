# 面板提速：解析缓存不能给出旧内容，压缩不能碰 MCP 流
import asyncio
import os

import frontmatter
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import bucket_manager
from bucket_manager import BucketManager
from panel_gzip import PanelGZipMiddleware


def _count_parses(monkeypatch):
    calls = []
    real = frontmatter.load
    monkeypatch.setattr(bucket_manager.frontmatter, "load", lambda p, *a, **k: calls.append(p) or real(p, *a, **k))
    return calls


def test_unchanged_files_are_parsed_once(test_config, monkeypatch):
    async def go():
        mgr = BucketManager(test_config)
        for i in range(3):
            await mgr.create(content=f"桶{i}", name=f"b{i}")
        first = await mgr.list_all(include_archive=True)
        calls = _count_parses(monkeypatch)
        assert await mgr.list_all(include_archive=True) == first
        assert calls == []

    asyncio.run(go())


def test_updates_moves_and_deletes_are_seen(test_config):
    async def go():
        mgr = BucketManager(test_config)
        a = await mgr.create(content="原来的话", name="a")
        b = await mgr.create(content="会沉底", name="b")
        await mgr.list_all(include_archive=True)

        await mgr.update(a, content="改过的话")
        await mgr.archive(b)
        by_id = {x["id"]: x for x in await mgr.list_all(include_archive=True)}
        assert "改过的话" in by_id[a]["content"]
        assert by_id[b]["metadata"]["type"] == "archived"

        os.remove(by_id[b]["path"])
        assert [x["id"] for x in await mgr.list_all(include_archive=True)] == [a]
        assert list(mgr._parse_cache) == [by_id[a]["path"]]

    asyncio.run(go())


def test_editing_a_returned_bucket_does_not_leak(test_config):
    async def go():
        mgr = BucketManager(test_config)
        await mgr.create(content="桶", name="a", tags=["一"])
        got = (await mgr.list_all())[0]
        got["metadata"]["tags"].append("脏")
        got["metadata"]["name"] = "脏"
        again = (await mgr.list_all())[0]["metadata"]
        assert again["name"] == "a" and "脏" not in again["tags"]

    asyncio.run(go())


def test_gzip_covers_panel_only():
    async def big(request):
        return JSONResponse({"x": "记忆" * 2000})

    app = Starlette(routes=[Route("/api/buckets", big), Route("/mcp", big)])
    app.add_middleware(PanelGZipMiddleware)
    client = TestClient(app)
    assert client.get("/api/buckets").headers.get("content-encoding") == "gzip"
    assert "content-encoding" not in client.get("/mcp").headers
