"""blender worker 的名单。

名单只放在内存里，不落盘，也不用数据库：
- daemon 带着口令（BW_TOKEN）连上来，就按它报的名字登记，出现在看板上；
- 它的连接全部断开就算离线，离线超过一段时间（默认 24 小时）就从名单里去掉；
- server 重启后名单是空的，各台的 daemon 会自动重新连上来，名单随之恢复。

每台 blender worker 的地址是 /w/<地址名>，地址名由名字换算得到（小写字母、数字和连字符）。
两台机器报了同一个名字时，后来的那台会被拒绝，并被告知要换名字：否则请求会被随机送到其中一台。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("bw.registry")

MIN_TOKEN_LENGTH = 16
MAX_NAME_LENGTH = 60
MAX_WORKERS = 200
INSTANCE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# 被拒绝的加入请求留多久、留多少条，给看板展示用
REFUSED_KEEP_SECONDS = 600.0
REFUSED_KEEP = 20


class JoinRefused(Exception):
    """不让这个 daemon 加入。status 是答复用的 HTTP 状态码，message 给人看。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Worker:
    slug: str  # 地址名：/w/<slug>
    name: str  # daemon 报的名字，显示用
    instance: str  # daemon 所在机器的编号，用来分辨“同一台重连”和“另一台重名”
    remote: str = ""
    version: str = ""
    first_seen: float = 0.0
    online: bool = False
    online_since: float | None = None
    last_seen: float = 0.0  # 最近一次在线的时刻


def slugify(name: str) -> str:
    """把名字换算成地址名。名字里有换算不了的字符（比如中文）时，加一小段校验码，避免不同的名字撞到同一个地址。"""
    ascii_text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    lossy = any(ch.isalnum() and not ch.isascii() for ch in name)
    if lossy or not slug:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:4]
        slug = f"{slug[:26].strip('-')}-{digest}" if slug else f"worker-{digest}"
    return slug[:32].strip("-")


def clean_name(name: str) -> str:
    return " ".join(name.split())[:MAX_NAME_LENGTH]


class WorkerRegistry:
    def __init__(self, token: str = "", keep_offline_seconds: float = 24 * 3600.0, settle_seconds: float = 60.0):
        self._token = token.strip()
        self.keep_offline_seconds = keep_offline_seconds
        self.settle_seconds = settle_seconds
        self._started = time.monotonic()
        self._workers: dict[str, Worker] = {}
        self._refused: dict[tuple[str, str], dict[str, Any]] = {}
        self._changed: asyncio.Event | None = None

    # ---- 口令 ----

    @property
    def problems(self) -> list[str]:
        if not self._token:
            return ["还没有配置加入口令（BW_TOKEN），任何 blender worker 都连不上来"]
        if len(self._token) < MIN_TOKEN_LENGTH:
            return [f"加入口令（BW_TOKEN）少于 {MIN_TOKEN_LENGTH} 个字符，为安全起见不接受任何 blender worker 连接"]
        return []

    def token_ok(self, presented: str) -> bool:
        if self.problems or not presented:
            return False
        return hmac.compare_digest(presented.encode("utf-8"), self._token.encode("utf-8"))

    # ---- 登记 ----

    def check(self, name: str, instance: str, *, remote: str = "", note: bool = True) -> Worker:
        """一个 daemon 想加入：可以就返回它将要登记成的样子，不行就抛出 JoinRefused。不改动名单。

        note=False 用于 daemon 的自检：被拒绝时不记到“最近被拒绝”的列表里。
        """
        name = clean_name(name)
        if not name:
            raise JoinRefused(400, "daemon 没有报名字（BW_WORKER_NAME）")
        if not INSTANCE_RE.match(instance):
            raise JoinRefused(400, "这个 daemon 的版本太旧，请从 server 重新下载 bw_daemon.py")
        slug = slugify(name)
        self._expire()
        current = self._workers.get(slug)
        if current is not None and current.instance != instance and current.online:
            reason = (
                f"名字“{name}”对应的地址 /w/{slug} 已经被另一台在线的 blender worker 占用"
                f"（{current.name}，来自 {current.remote or '未知地址'}）。"
                "请给这台换一个名字（BW_WORKER_NAME）后重启 daemon"
            )
            if note:
                self._remember_refusal(slug, instance, name, remote, reason)
            raise JoinRefused(409, reason)
        if current is None and len(self._workers) >= MAX_WORKERS:
            raise JoinRefused(503, f"登记的 blender worker 已经有 {MAX_WORKERS} 台，不再接受新的")
        return Worker(slug, name, instance, remote=remote)

    def enlist(self, name: str, instance: str, *, remote: str = "", version: str = "") -> Worker:
        """把这个 daemon 记进名单（或更新已有的那一条）。连接握手完成之后调用，之后紧接着调用 connected。"""
        candidate = self.check(name, instance, remote=remote)
        self._refused.pop((candidate.slug, instance), None)
        current = self._workers.get(candidate.slug)
        if current is None or current.instance != instance:
            if current is not None:
                log.info("blender worker %s 换成了另一台机器（原来那台已离线）", candidate.slug)
            now = time.time()
            current = self._workers[candidate.slug] = Worker(
                candidate.slug, candidate.name, instance, first_seen=now, last_seen=now
            )
        current.name = candidate.name
        current.remote = remote or current.remote
        current.version = version or current.version
        return current

    def connected(self, slug: str) -> None:
        """这台有了第一条可用的连接。"""
        worker = self._workers.get(slug)
        if worker is None:
            return
        now = time.time()
        worker.online = True
        worker.online_since = now
        worker.last_seen = now
        self._notify()

    def disconnected(self, slug: str) -> None:
        """这台的连接全部断开了。"""
        worker = self._workers.get(slug)
        if worker is None:
            return
        worker.online = False
        worker.online_since = None
        worker.last_seen = time.time()

    # ---- 查询 ----

    def workers(self) -> list[Worker]:
        self._expire()
        return sorted(self._workers.values(), key=lambda w: (w.name.lower(), w.slug))

    def get(self, slug: str) -> Worker | None:
        self._expire()
        return self._workers.get(slug)

    def only(self) -> Worker | None:
        """名单里只有一台时返回它：这时不带 /w/<名字> 的地址也知道该送到哪里。"""
        self._expire()
        return next(iter(self._workers.values())) if len(self._workers) == 1 else None

    @property
    def settling(self) -> bool:
        """server 刚启动：各台的 daemon 还在重新连上来，这时名单不全是正常的。"""
        return time.monotonic() - self._started < self.settle_seconds

    async def wait_for(self, slug: str | None, timeout: float) -> Worker | None:
        """等某一台登记上来，最多等 timeout 秒。slug 为空时：等到名单里有了任意一台，再看是不是恰好只有一台。"""
        deadline = time.monotonic() + timeout
        while True:
            if slug:
                worker = self.get(slug)
                if worker is not None:
                    return worker
            elif self.workers():
                return self.only()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if self._changed is None:
                self._changed = asyncio.Event()
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except asyncio.TimeoutError:
                pass

    def refused(self) -> list[dict[str, Any]]:
        """最近被拒绝的加入请求（名字重复），给看板提示管理员用。"""
        now = time.time()
        for key in [k for k, item in self._refused.items() if now - item["at"] > REFUSED_KEEP_SECONDS]:
            del self._refused[key]
        return sorted(self._refused.values(), key=lambda item: item["at"], reverse=True)

    # ---- 内部 ----

    def _notify(self) -> None:
        if self._changed is not None:
            self._changed.set()

    def _expire(self) -> None:
        if not self._workers:
            return
        cutoff = time.time() - self.keep_offline_seconds
        for slug in [s for s, w in self._workers.items() if not w.online and w.last_seen < cutoff]:
            log.info("blender worker %s 离线太久，已从名单里去掉", slug)
            del self._workers[slug]

    def _remember_refusal(self, slug: str, instance: str, name: str, remote: str, reason: str) -> None:
        key = (slug, instance)
        if key not in self._refused:
            log.warning("拒绝了来自 %s 的 blender worker：%s", remote or "?", reason)
            if len(self._refused) >= REFUSED_KEEP:
                oldest = min(self._refused, key=lambda k: self._refused[k]["at"])
                del self._refused[oldest]
        self._refused[key] = {"name": name, "slug": slug, "remote": remote, "reason": reason, "at": time.time()}
