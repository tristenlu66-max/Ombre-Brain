# ============================================================
# Surfacing seats — 默认 breath 的座位怎么分 (2026-12-29)
#
# 为什么拆出来：
#   鸿湍说：breath 的时候，想让我更多记起最近几天的事，和一些很重要的事；
#   钉选的也要留位置，但要有 token 限制。
#   当时查下来：
#     1. 只有 15 小时内的新桶优先展开。昨天、前天的只剩一行标题，
#        大前天的连标题都没有。
#     2. 重要度 8 以上的活跃桶有 146 只，100 只排在一百名以后，
#        空 breath 只从前二十名里抽，它们几乎轮不到。
#     3. 钉选一次吃掉 7789 / 12000，剩下的全被当天的桶占满。
#
# 这里只做挑选和截断，不碰 IO、不调 API，纯函数，好测。
#
# 规则：
#   - 钉选：L1 是规矩，先装，最多占 65%；L2/L3 合起来最多 10%，单张有上限。
#   - 最近三天：今天、昨天、前天轮流坐，每天里要紧的先坐；最新那只永远第一。
#   - 要紧的事：重要度 8 以上留 3 个座，最久没露面的先坐，
#     其中第一个座只给 9 以上。
#   - 剩下的预算照旧按权重浮现。
# ============================================================

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pinned_surfacing import is_wander, parse_ts
from utils import count_tokens_approx

SGT_OFFSET = timedelta(hours=8)
DAY_STARTS_AT = timedelta(hours=5)   # 凌晨五点才算新的一天：夜里一点说的话还是「昨晚」
RECENT_DAYS = 3
DAY_LABELS = ("今天", "昨天", "前天")

PINNED_L1_SHARE = 0.65
PINNED_REST_SHARE = 0.10
PINNED_CARD_TOKENS = 450     # L2/L3 单张上限
RECENT_CARD_TOKENS = 800     # 近三天单只上限，免得一只长日记吃掉三天的位置
IMPORTANT_CARD_TOKENS = 500
MIN_SEAT_TOKENS = 150        # 剩的比这还少就收工，别为了塞不下的桶白调脱水 API

IMPORTANT_MIN = 8
IMPORTANT_TOP = 9
IMPORTANT_SEATS = 3
IMPORTANT_SHARE = 0.25       # 钉选之后剩下的预算里，先替要紧的事扣下这么多

TRIM_MARK = "…（截短了，全文用 ID 看）"


def importance_of(meta: dict) -> int:
    try:
        return int(meta.get("importance", 5))
    except (TypeError, ValueError):
        return 5


def trim_to_tokens(text: str, limit: int) -> str:
    """超过 limit 就从尾巴截，不改字；没超原样返回。"""
    if count_tokens_approx(text) <= limit:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count_tokens_approx(text[:mid] + TRIM_MARK) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + TRIM_MARK


def fit_pinned(cards: list[tuple[str, str, bool]], max_tokens: int) -> tuple[list[str], list[str], int]:
    """
    cards = [(渲染好的文本, 桶ID, 是不是L1)]，已按优先级排好。
    L1 和其余钉选各有各的额度，谁也挤不掉谁；装不下的跳过，继续往后看。
    返回 (留下的文本, 留下的ID, 用掉的token)。
    """
    left = {True: int(max_tokens * PINNED_L1_SHARE), False: int(max_tokens * PINNED_REST_SHARE)}
    texts, ids, used = [], [], 0
    for text, bid, is_l1 in cards:
        if not is_l1:
            text = trim_to_tokens(text, PINNED_CARD_TOKENS)
        t = count_tokens_approx(text)
        if t > left[is_l1]:
            continue
        left[is_l1] -= t
        texts.append(text)
        ids.append(bid)
        used += t
    return texts, ids, used


def days_ago(meta: dict, now: datetime) -> int | None:
    """0=今天 1=昨天 2=前天，按新加坡时间、凌晨五点换日。now 是 naive UTC。"""
    dt = parse_ts(meta.get("created"))
    if dt is None:
        return None
    shift = SGT_OFFSET - DAY_STARTS_AT
    return max(0, ((now + shift).date() - (dt + shift).date()).days)


def pick_recent(buckets: list[dict], now: datetime | None = None) -> list[tuple[dict, str]]:
    """
    最近三天的桶，按入座顺序排好：[(桶, 今天/昨天/前天)]。
    最新那只第一个坐；之后今天、昨天、前天轮流，每天里重要度高的先，
    同样重要的新的先。wander 是梦，不算发生过的事，不占座。
    """
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    days: list[list[dict]] = [[] for _ in range(RECENT_DAYS)]
    for b in buckets:
        meta = b["metadata"]
        n = days_ago(meta, now)
        if n is None or n >= RECENT_DAYS or is_wander(meta):
            continue
        days[n].append(b)

    def created(b):
        return str(b["metadata"].get("created", ""))

    out: list[tuple[dict, str]] = []
    everyone = [(b, n) for n, day in enumerate(days) for b in day]
    if not everyone:
        return out
    newest, newest_day = max(everyone, key=lambda x: created(x[0]))
    out.append((newest, DAY_LABELS[newest_day]))
    days[newest_day].remove(newest)
    for day in days:
        day.sort(key=lambda b: (importance_of(b["metadata"]), created(b)), reverse=True)

    # 最新那只已经替它那天坐过一轮，所以从它的下一天接着轮
    turn = newest_day + 1
    while any(days):
        n = turn % RECENT_DAYS
        if days[n]:
            out.append((days[n].pop(0), DAY_LABELS[n]))
        turn += 1
    return out


def pick_important(buckets: list[dict], exclude: set, seats: int = IMPORTANT_SEATS) -> list[dict]:
    """
    重要度 8 以上、这次还没出场的桶，最久没露面的先坐（没露过面的最先）。
    第一个座只给 9 以上；没有 9 以上的，就让给 8。
    露面时间读 last_hit_at，breath 每次出过的桶都会记，所以会自己轮下去。
    """
    if seats <= 0:
        return []
    pool = [
        b for b in buckets
        if b["id"] not in exclude
        and importance_of(b["metadata"]) >= IMPORTANT_MIN
        and not is_wander(b["metadata"])
    ]
    pool.sort(key=lambda b: str(b["metadata"].get("created", "")), reverse=True)
    pool.sort(key=lambda b: -importance_of(b["metadata"]))
    pool.sort(key=lambda b: str(b["metadata"].get("last_hit_at") or ""))
    first = next((b for b in pool if importance_of(b["metadata"]) >= IMPORTANT_TOP), None)
    if first is None:
        return pool[:seats]
    return [first] + [b for b in pool if b["id"] != first["id"]][:seats - 1]
