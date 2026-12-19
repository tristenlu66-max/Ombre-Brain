# 日历/时间线要算上被衰减归档的桶（八九月日历一片空白那次）
import asyncio
import json
from datetime import datetime
from unittest.mock import MagicMock

import routes
from bucket_manager import BucketManager


def _req(**params):
    r = MagicMock()
    r.query_params = params
    return r


def test_calendar_and_timeline_include_archived(test_config, monkeypatch):
    mgr = BucketManager(test_config)
    monkeypatch.setattr(routes, "_bucket_mgr", mgr)
    monkeypatch.setattr(routes, "_require_auth", lambda request: None)

    now = datetime.now()
    y, m, day = now.year, now.month, now.strftime("%Y-%m-%d")

    async def go():
        live = await mgr.create(content="还在动态区的桶", name="live")
        sunk = await mgr.create(content="被衰减沉底的桶", name="sunk")
        assert await mgr.archive(sunk)

        cal = json.loads((await routes.api_calendar_summary(_req(year=str(y), month=str(m)))).body)
        assert cal[day]["count"] == 2
        assert cal[day]["types"].get("archived") == 1

        tl = json.loads((await routes.api_timeline(_req(year=str(y), month=str(m)))).body)
        ids = {item["id"]: item["type"] for item in tl[day]}
        assert ids[live] == "dynamic"
        assert ids[sunk] == "archived"

    asyncio.run(go())
