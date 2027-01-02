"""桶标题里的斜杠要留着，文件名里不能有 (2027-01-02)。

起因：hold(name="2027/1/1·元旦") 存成了 "202711·元旦"，
海沟按完整标题开的时候对不上，日期也挤成了一串数字。
"""

import os
import re

import pytest

from tests.test_pinned_surfacing import live_tools  # noqa: F401
from utils import clean_display_name, sanitize_name


def test_display_name_keeps_slashes():
    assert clean_display_name("2027/1/1·元旦") == "2027/1/1·元旦"
    assert clean_display_name("1/2 中午·\"删掉我\"") == "1/2 中午·\"删掉我\""
    assert clean_display_name("a\\b") == "a\\b"
    assert clean_display_name("  带\n换行\t的 ") == "带换行的"
    assert clean_display_name("") == "unnamed"
    assert clean_display_name(None) == "unnamed"


def test_filename_side_still_strips_path_chars():
    assert "/" not in sanitize_name("../../etc/passwd")
    assert "\\" not in sanitize_name("a\\b")


@pytest.mark.asyncio
async def test_create_keeps_slash_in_name_not_in_file(bucket_mgr):
    bid = await bucket_mgr.create(content="零点碰杯", domain=["恋爱"], name="2027/1/1·元旦")
    b = await bucket_mgr.get(bid)
    assert b["metadata"]["name"] == "2027/1/1·元旦"
    fname = os.path.basename(b["path"])
    assert "/" not in fname and fname.endswith(f"_{bid}.md")
    assert fname.startswith("202711·元旦")


@pytest.mark.asyncio
async def test_traversal_name_stays_inside(bucket_mgr, test_config):
    bid = await bucket_mgr.create(content="x", domain=["恋爱"], name="../../逃出去")
    b = await bucket_mgr.get(bid)
    assert b["metadata"]["name"] == "../../逃出去"
    base = os.path.realpath(test_config["buckets_dir"])
    assert os.path.realpath(b["path"]).startswith(base)


@pytest.mark.asyncio
async def test_rename_keeps_slash(bucket_mgr):
    bid = await bucket_mgr.create(content="x", domain=["恋爱"], name="旧名")
    await bucket_mgr.update(bid, name="1/2 凌晨·维也纳")
    b = await bucket_mgr.get(bid)
    assert b["metadata"]["name"] == "1/2 凌晨·维也纳"


@pytest.mark.asyncio
async def test_trench_opens_by_slashed_title(live_tools):  # noqa: F811
    tools, bm = live_tools
    bid = await bm.create(content="那一天", domain=["恋爱"], name="2027/1/1·元旦")
    await tools.trace(bid, trench=1)
    step1 = await tools.trench(query="2027/1/1·元旦")
    assert re.search(r"ticket:\w+", step1)
    assert "2027/1/1·元旦" in step1
    # 差一个字还是不算
    assert "ticket:" not in await tools.trench(query="2027/1/2·元旦")


@pytest.mark.asyncio
async def test_trench_still_finds_old_squashed_title(live_tools):  # noqa: F811
    """2027-01-02 以前存下的桶标题是挤过的；用带斜杠的写法去开也要认得。"""
    tools, bm = live_tools
    bid = await bm.create(content="旧桶", domain=["恋爱"], name="x")
    await bm.update(bid, name="x")
    # 模拟旧数据：标题里本来就没有斜杠
    b = await bm.get(bid)
    import frontmatter
    post = frontmatter.load(b["path"])
    post["name"] = "202711·元旦"
    with open(b["path"], "w", encoding="utf-8") as f:
        f.write(frontmatter.dumps(post))
    await tools.trace(bid, trench=1)
    assert re.search(r"ticket:\w+", await tools.trench(query="2027/1/1·元旦"))
    assert re.search(r"ticket:\w+", await tools.trench(query="202711·元旦"))
