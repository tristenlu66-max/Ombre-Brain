"""海沟的门：凭条和打开记录 (2027-01-02)。

桶文件怎么搬在 bucket_manager.py，这里只管「两步才打得开」。
凭条放在进程内存里，重启就作废，最坏是从第一步重来。
"""
from __future__ import annotations

import json
import os
import secrets
import time

from utils import now_iso

TTL_SECONDS = 600


class TrenchGate:
    def __init__(self, log_path: str, clock=time.monotonic):
        self.log_path = str(log_path)
        self._clock = clock
        self._tickets: dict[str, tuple[str, float]] = {}   # 凭条 -> (桶ID, 过期时刻)
        self._opened: dict[str, float] = {}                # 桶ID -> 捞回许可的过期时刻

    def issue(self, bucket_id: str) -> str:
        now = self._clock()
        self._tickets = {t: v for t, v in self._tickets.items() if v[1] > now}
        ticket = secrets.token_hex(4)
        self._tickets[ticket] = (bucket_id, now + TTL_SECONDS)
        return ticket

    def peek(self, ticket: str) -> str | None:
        """凭条对应哪只桶；过期或没见过返回 None。不消耗凭条。"""
        bucket_id, expires = self._tickets.get(ticket.strip(), ("", 0.0))
        return bucket_id if bucket_id and expires > self._clock() else None

    def open(self, ticket: str, name: str, reason: str) -> None:
        """先记一笔再放行，用掉凭条。写不进记录就抛 OSError，凭条还在。"""
        bucket_id = self.peek(ticket)
        if not bucket_id:
            raise KeyError("invalid ticket")
        os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
        entry = {"at": now_iso(), "bucket_id": bucket_id, "name": name, "reason": reason.strip()}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        del self._tickets[ticket.strip()]
        self._opened[bucket_id] = self._clock() + TTL_SECONDS

    def recently_opened(self, bucket_id: str) -> bool:
        return self._opened.get(bucket_id, 0.0) > self._clock()

    def forget(self, bucket_id: str) -> None:
        self._opened.pop(bucket_id, None)
