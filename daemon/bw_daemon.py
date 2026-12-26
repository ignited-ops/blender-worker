#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""blender worker 上的常驻程序（daemon）。

它主动连到 server，并通过这些连接把请求转给本机的 Flamenco。server 不需要能访问这台机器。
连上之后这台机器就会自动出现在 server 的看板上，不用事先在 server 上登记。
常驻时它还顺带照看本机：按保留天数清理过期的渲染结果；Flamenco Worker 被 Manager 标成 error 时请求把它唤醒。
只依赖 Python 标准库，Python 3.9 及以上即可运行：系统自带的 python3 或 Blender 自带的 Python 都可以。

用法：
    python3 bw_daemon.py run --env-file daemon.env     # 常驻运行
    python3 bw_daemon.py check --env-file daemon.env   # 逐项检查这台机器和到 server 的连接，不常驻
    python3 bw_daemon.py info --env-file daemon.env    # 打印本机信息（Blender、渲染设备、磁盘等）
    python3 bw_daemon.py cleanup --days 30             # 预览会清理哪些渲染结果，加 --delete 才真正删除
    python3 bw_daemon.py version

配置既可以写在 --env-file 指向的文件里，也可以用同名环境变量或命令行参数给出：
    BW_SERVER_URL         server 的地址，例如 http://render.example.internal:8080
    BW_TOKEN              加入口令，和 server 上的 BW_TOKEN 是同一个值（或用 BW_TOKEN_FILE 指向存口令的文件）
    BW_WORKER_NAME        这台的名字，默认取主机名；同一个 server 上不能和别的机器重名
    BW_FLAMENCO_URL       本机 Flamenco Manager 的地址，默认 http://127.0.0.1:8080
    BW_RENDERS_DIR        渲染结果目录，默认 /Users/Shared/flamenco/renders
    BW_BLENDER_BIN        Blender 可执行文件，默认自动查找
    BW_CONNS              在 server 的每个实例上保持几条待命连接，默认 4
    BW_RETENTION_DAYS     渲染结果保留天数，0 表示不自动清理（默认）
    BW_CA_FILE            校验 server 证书用的 CA 证书文件（PEM）；server 的证书由公司内部 CA 签发时需要
    BW_TLS_INSECURE       设为 1 时不校验 server 的证书（只在排查问题时临时使用）
    BW_ID_FILE            存这台机器编号的文件，默认放在配置文件旁边（daemon-id）
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import email.utils
import hashlib
import html
import http.server
import json
import logging
import mimetypes
import os
import platform
import random
import re
import secrets
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

VERSION = "0.3.0"
PROTOCOL = 3
TUNNEL_PATH = "/_tunnel"

CHUNK = 64 * 1024  # 每个数据帧最多带这么多字节
WINDOW = 4 * 1024 * 1024  # 对端没确认消费之前，最多先发这么多
ACK_EVERY = 512 * 1024  # 每消费这么多字节确认一次
MAX_FRAME = 32 * 1024 * 1024

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

log = logging.getLogger("bw-daemon")


# --------------------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------------------


@dataclass
class Config:
    server: str = ""
    token: str = ""
    name: str = ""
    instance: str = ""  # 这台机器的编号，server 用它分辨“同一台重连”和“另一台重名”；留空时从 id_file 读
    id_file: str = ""
    flamenco: str = "http://127.0.0.1:8080"
    renders: str = "/Users/Shared/flamenco/renders"
    blender: str = ""
    conns: int = 4
    max_conns: int = 32
    max_age: float = 180.0
    ping_interval: float = 25.0
    ping_timeout: float = 10.0
    retention_days: int = 0
    insecure: bool = False
    ca_file: str = ""


def load_env_file(path: str) -> Dict[str, str]:
    """读 KEY=VALUE 形式的配置文件；# 开头的行是注释，值两边的引号会去掉。"""
    values: Dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export ") :].lstrip()
            key, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key.strip()] = value
    return values


_INSTANCE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _read_instance_id(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return value if _INSTANCE_RE.match(value) else ""


def load_instance_id(path: str) -> str:
    """这台机器的编号：第一次用到时随机生成，存在 path 里，以后一直用同一个。

    文件读不了也写不了时，这次运行临时用一个新的编号，不影响连接。
    """
    path = os.path.expanduser(path)
    value = _read_instance_id(path)
    if value:
        return value
    value = secrets.token_hex(8)
    data = (value + "\n").encode("ascii")
    try:
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        try:
            # 只在文件还不存在时创建：daemon 和自检同时第一次运行时，两边要拿到同一个编号
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            for _ in range(20):  # 另一个进程刚创建，可能还没写完
                other = _read_instance_id(path)
                if other:
                    return other
                time.sleep(0.05)
            # 文件一直不像编号（被改坏了）：换成新的
            temp = "%s.%d.tmp" % (path, os.getpid())
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(temp, path)
            return value
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except OSError:
        pass
    return value


def instance_id(cfg: "Config") -> str:
    """这台机器的编号。只在真正要连 server 时才去读（或生成）它。"""
    if not cfg.instance:
        cfg.instance = load_instance_id(cfg.id_file) if cfg.id_file else secrets.token_hex(8)
    return cfg.instance


def build_config(args: argparse.Namespace) -> Config:
    """优先级：命令行参数 > 环境变量 > 配置文件 > 默认值。"""
    file_values: Dict[str, str] = {}
    if getattr(args, "env_file", None):
        file_values = load_env_file(args.env_file)

    def pick(flag: str, env: str, default: str = "") -> str:
        value = getattr(args, flag, None)
        if value not in (None, ""):
            return str(value)
        if os.environ.get(env):
            return os.environ[env]
        return file_values.get(env, default)

    cfg = Config()
    cfg.server = pick("server", "BW_SERVER_URL").rstrip("/")
    cfg.token = pick("token", "BW_TOKEN").strip()
    token_file = pick("token_file", "BW_TOKEN_FILE")
    if not cfg.token and token_file:
        with open(os.path.expanduser(token_file), "r", encoding="utf-8") as fh:
            cfg.token = fh.read().strip()
    cfg.name = pick("name", "BW_WORKER_NAME") or socket.gethostname()
    cfg.id_file = pick("id_file", "BW_ID_FILE")
    if not cfg.id_file:
        env_file = getattr(args, "env_file", None)
        folder = os.path.dirname(os.path.abspath(env_file)) if env_file else os.path.expanduser("~")
        cfg.id_file = os.path.join(folder, "daemon-id" if env_file else ".bw-daemon-id")
    cfg.flamenco = pick("flamenco", "BW_FLAMENCO_URL", cfg.flamenco).rstrip("/")
    cfg.renders = pick("renders", "BW_RENDERS_DIR", cfg.renders)
    cfg.blender = pick("blender", "BW_BLENDER_BIN")
    cfg.conns = max(1, int(pick("conns", "BW_CONNS", str(cfg.conns))))
    cfg.retention_days = max(0, int(pick("retention_days", "BW_RETENTION_DAYS", "0") or 0))
    cfg.insecure = pick("insecure", "BW_TLS_INSECURE", "") in ("1", "true", "True", "yes")
    cfg.ca_file = pick("ca_file", "BW_CA_FILE")
    return cfg


# --------------------------------------------------------------------------------------
# WebSocket（客户端一侧，只实现这里用得到的部分）
# --------------------------------------------------------------------------------------


class ProtocolError(Exception):
    pass


class HandshakeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__("HTTP %d %s" % (status, message))
        self.status = status
        self.message = message


def _mask(data: bytes, key: bytes) -> bytes:
    n = len(data)
    if n == 0:
        return data
    full = key * (n // 4) + key[: n % 4]
    return (int.from_bytes(data, "big") ^ int.from_bytes(full, "big")).to_bytes(n, "big")


def encode_frame(opcode: int, payload: bytes, masked: bool = True) -> bytes:
    """组一个完整的帧。客户端发出的帧按协议必须带掩码。"""
    n = len(payload)
    head = bytearray([0x80 | opcode])
    mask_bit = 0x80 if masked else 0
    if n < 126:
        head.append(mask_bit | n)
    elif n < 65536:
        head.append(mask_bit | 126)
        head += struct.pack("!H", n)
    else:
        head.append(mask_bit | 127)
        head += struct.pack("!Q", n)
    if not masked:
        return bytes(head) + payload
    key = os.urandom(4)
    return bytes(head) + key + _mask(payload, key)


async def read_frame(reader: asyncio.StreamReader) -> Tuple[bool, int, bytes]:
    b0, b1 = await reader.readexactly(2)
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    n = b1 & 0x7F
    if n == 126:
        (n,) = struct.unpack("!H", await reader.readexactly(2))
    elif n == 127:
        (n,) = struct.unpack("!Q", await reader.readexactly(8))
    if n > MAX_FRAME:
        raise ProtocolError("帧过大：%d 字节" % n)
    key = await reader.readexactly(4) if masked else None
    payload = await reader.readexactly(n) if n else b""
    if key:
        payload = _mask(payload, key)
    return fin, opcode, payload


def _split_server_url(server: str) -> Tuple[bool, str, int, str]:
    u = urllib.parse.urlsplit(server)
    scheme = (u.scheme or "http").lower()
    if scheme not in ("http", "https", "ws", "wss"):
        raise ValueError("server 地址要以 http:// 或 https:// 开头：%s" % server)
    tls = scheme in ("https", "wss")
    host = u.hostname or ""
    if not host:
        raise ValueError("server 地址里没有主机名：%s" % server)
    port = u.port or (443 if tls else 80)
    return tls, host, port, u.path.rstrip("/")


# Python 自己没有带根证书时，依次试这些系统位置
_CA_BUNDLES = ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")


def tls_context(cfg: Config) -> ssl.SSLContext:
    """校验 server 证书用的设置。"""
    ctx = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if not paths.cafile and not paths.capath:
        # 有些 Python（比如 Blender 自带的那个）没有带根证书，改用系统的那一份
        for bundle in _CA_BUNDLES:
            if os.path.isfile(bundle):
                ctx.load_verify_locations(cafile=bundle)
                break
    if cfg.ca_file:
        ctx.load_verify_locations(cafile=os.path.expanduser(cfg.ca_file))
    if cfg.insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def ws_connect(
    cfg: Config, timeout: float = 10.0, probe: bool = False
) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter, Dict[str, str]]:
    """连到 server 的隧道入口并完成握手，返回读写两端和响应头。"""
    tls, host, port, prefix = _split_server_url(cfg.server)
    ctx: Optional[ssl.SSLContext] = tls_context(cfg) if tls else None
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ctx, limit=1 << 20), timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        default_port = 443 if tls else 80
        host_header = host if port == default_port else "%s:%d" % (host, port)
        if ":" in host and not host.startswith("["):
            host_header = "[%s]" % host if port == default_port else "[%s]:%d" % (host, port)
        lines = [
            "GET %s%s HTTP/1.1" % (prefix, TUNNEL_PATH),
            "Host: %s" % host_header,
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Key: %s" % key,
            "Sec-WebSocket-Version: 13",
            "Authorization: Bearer %s" % cfg.token,
            "User-Agent: bw-daemon/%s" % VERSION,
            "X-Tunnel-Protocol: %d" % PROTOCOL,
            "X-Daemon-Name: %s" % urllib.parse.quote(cfg.name, safe=""),
            "X-Daemon-Id: %s" % instance_id(cfg),
        ]
        if probe:
            lines.append("X-Tunnel-Probe: 1")
        lines += ["", ""]
        writer.write("\r\n".join(lines).encode("ascii"))
        await asyncio.wait_for(writer.drain(), timeout)
        status_line = (await asyncio.wait_for(reader.readline(), timeout)).decode("latin-1").strip()
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or not parts[1].isdigit():
            raise ProtocolError("server 的响应不是 HTTP：%r" % status_line[:80])
        status = int(parts[1])
        headers: Dict[str, str] = {}
        while True:
            line = (await asyncio.wait_for(reader.readline(), timeout)).decode("latin-1")
            if line in ("\r\n", "\n", ""):
                break
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        if status != 101:
            body = b""
            try:
                length = min(int(headers.get("content-length", "0") or 0), 2000)
                if length:
                    body = await asyncio.wait_for(reader.readexactly(length), 3)
            except Exception:
                pass
            raise HandshakeError(status, body.decode("utf-8", "replace").strip()[:300])
        expect = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
        if headers.get("sec-websocket-accept") != expect:
            raise ProtocolError("握手校验没有通过，对端可能不是本项目的 server")
        return reader, writer, headers
    except BaseException:
        writer.close()
        raise


async def probe(cfg: Config, timeout: float = 10.0) -> Dict[str, Any]:
    """只握一次手就断开：确认 server 的地址、口令、名字和 WebSocket 通路都没有问题。

    server 认得出这是探测，答复之后就关闭，不会把它当成可以转发请求的连接。
    """
    reader, writer, headers = await ws_connect(cfg, timeout, probe=True)
    result: Dict[str, Any] = {
        "worker": headers.get("x-tunnel-worker", ""),
        "instance": headers.get("x-tunnel-instance", ""),
        "protocol": headers.get("x-tunnel-protocol", ""),
        "name": "",
        "online": False,
        "frames": False,
    }
    try:
        if headers.get("x-tunnel-probe") == "ok":
            try:
                _fin, opcode, data = await asyncio.wait_for(read_frame(reader), timeout)
                answer = json.loads(data.decode("utf-8")) if opcode == OP_TEXT else None
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
                raise ProtocolError(
                    "握手成功了，但收不到 server 随后发来的数据：中间的网关可能不支持 WebSocket"
                ) from None
            except ValueError:
                raise ProtocolError("看不懂 server 对探测的答复") from None
            if isinstance(answer, dict):
                result["name"] = str(answer.get("name", ""))
                result["online"] = bool(answer.get("online"))
                result["frames"] = True
        try:
            writer.write(encode_frame(OP_CLOSE, struct.pack("!H", 1000)))
            await asyncio.wait_for(writer.drain(), 2)
        except Exception:
            pass
        return result
    finally:
        writer.close()


def connect_problem(exc: BaseException) -> str:
    """把连不上 server 的原因说成能照着处理的话。"""
    if isinstance(exc, HandshakeError):
        if exc.status == 401:
            return "server 不认这个口令（HTTP 401）：%s" % exc.message
        if exc.status == 409:
            return "server 没有让这台加入（HTTP 409）：%s" % exc.message
        if exc.status == 503:
            return "server 现在不接受 blender worker 加入（HTTP 503）：%s" % exc.message
        return "server 返回 HTTP %d %s" % (exc.status, exc.message)
    if isinstance(exc, ssl.SSLCertVerificationError):
        return (
            "连不上 server：证书校验没有通过（%s）。server 的证书由公司内部 CA 签发时，"
            "把 CA 证书导出成 PEM 文件，再用 BW_CA_FILE 指向它" % (exc.verify_message or _describe(exc))
        )
    if isinstance(exc, asyncio.TimeoutError):
        return "连不上 server：连接超时，对方没有回应"
    return "连不上 server：%s" % _describe(exc)


# --------------------------------------------------------------------------------------
# 一条隧道连接
# --------------------------------------------------------------------------------------


class Credit:
    """发送额度。对端每确认消费掉一段，额度就补回来，避免在慢的一端堆积数据。"""

    def __init__(self, window: int):
        self._avail = window
        self._event = asyncio.Event()

    async def take(self, n: int) -> None:
        while self._avail < n:
            self._event.clear()
            await self._event.wait()
        self._avail -= n

    def give(self, n: int) -> None:
        self._avail += n
        self._event.set()


class Exchange:
    """一次请求从开始到结束：一头是 server 发来的字节，一头是本机目标。"""

    def __init__(self, xid: Any, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.xid = xid
        self.reader = reader
        self.writer = writer
        self.inbox: "asyncio.Queue[bytes]" = asyncio.Queue()
        self.credit = Credit(WINDOW)
        self.consumed = 0
        self.tasks: List["asyncio.Future[Any]"] = []


class Link:
    def __init__(
        self,
        client: "TunnelClient",
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        headers: Dict[str, str],
    ):
        self.client = client
        self.reader = reader
        self.writer = writer
        self.instance = headers.get("x-tunnel-instance", "") or "-"
        self.worker = headers.get("x-tunnel-worker", "")
        self.created = time.monotonic()
        # 各条连接的寿命错开，避免同时更换
        self.max_age = client.cfg.max_age * random.uniform(0.75, 1.25)
        self.busy = False
        self.retiring = False
        self.closed = False
        self.exchange: Optional[Exchange] = None
        self._wlock = asyncio.Lock()
        self._pong = asyncio.Event()
        self._frag_text: Optional[List[bytes]] = None
        self._frag_binary = False

    # ---- 发送 ----

    async def _send(self, opcode: int, payload: bytes) -> None:
        async with self._wlock:
            self.writer.write(encode_frame(opcode, payload))
            await self.writer.drain()

    async def _send_json(self, obj: Dict[str, Any]) -> None:
        await self._send(OP_TEXT, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    # ---- 生命周期 ----

    async def run(self) -> None:
        keepalive = asyncio.ensure_future(self._keepalive())
        try:
            await self._read_loop()
        except (asyncio.IncompleteReadError, ConnectionError, OSError, ProtocolError, ssl.SSLError):
            pass
        finally:
            self.closed = True
            keepalive.cancel()
            await self._end_exchange()
            self._abort()

    def _abort(self) -> None:
        try:
            self.writer.transport.abort()
        except Exception:
            pass

    async def retire(self) -> None:
        """到了寿命的连接：只在确实空闲时才关，正在接手请求的留到下一轮。"""
        if self.busy or self.closed:
            return
        await self.close()

    async def close(self) -> None:
        """正常收尾：告诉对端后关闭。"""
        if self.closed:
            return
        self.closed = True
        try:
            await asyncio.wait_for(self._send(OP_CLOSE, struct.pack("!H", 1000)), 2)
        except Exception:
            pass
        self._abort()

    async def _keepalive(self) -> None:
        cfg = self.client.cfg
        while True:
            await asyncio.sleep(cfg.ping_interval * random.uniform(0.8, 1.2))
            self._pong.clear()
            try:
                await self._send(OP_PING, os.urandom(4))
                await asyncio.wait_for(self._pong.wait(), cfg.ping_timeout)
            except (asyncio.TimeoutError, ConnectionError, OSError):
                # 对端没有回应：这条连接已经失效，丢掉后会自动补一条新的
                self._abort()
                return

    async def _read_loop(self) -> None:
        while True:
            fin, op, payload = await read_frame(self.reader)
            if op == OP_BINARY:
                self._frag_binary = not fin
                self._on_data(payload)
            elif op == OP_CONT and self._frag_binary:
                self._frag_binary = not fin
                self._on_data(payload)
            elif op == OP_TEXT or (op == OP_CONT and self._frag_text is not None):
                if self._frag_text is None:
                    self._frag_text = []
                self._frag_text.append(payload)
                if fin:
                    text = b"".join(self._frag_text)
                    self._frag_text = None
                    await self._on_control(text)
            elif op == OP_PING:
                await self._send(OP_PONG, payload)
            elif op == OP_PONG:
                self._pong.set()
            elif op == OP_CLOSE:
                try:
                    await asyncio.wait_for(self._send(OP_CLOSE, payload[:2]), 2)
                except Exception:
                    pass
                return

    def _on_data(self, payload: bytes) -> None:
        ex = self.exchange
        if ex is not None and payload:
            ex.inbox.put_nowait(payload)

    async def _on_control(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            return
        op = msg.get("op")
        if op == "open":
            await self._open(msg)
        elif op == "ack":
            ex = self.exchange
            if ex is not None and msg.get("id") == ex.xid:
                ex.credit.give(int(msg.get("n", 0)))
        elif op == "close":
            await self._end_exchange()
            await self._send_json({"op": "closed", "id": msg.get("id")})

    # ---- 一次请求 ----

    async def _open(self, msg: Dict[str, Any]) -> None:
        xid = msg.get("id")
        if self.closed:
            return  # 这条连接正在关闭，server 会改用别的连接
        if self.exchange is not None:
            await self._end_exchange()
        self.busy = True
        try:
            if msg.get("target") == "local":
                reader, writer = await self.client.open_local()
            else:
                reader, writer = await self.client.open_flamenco()
        except Exception as exc:  # 本机目标连不上：告诉 server，这条连接仍然可用
            self.busy = False
            await self._send_json({"op": "error", "id": xid, "message": _describe(exc)})
            self.client.changed()
            return
        ex = Exchange(xid, reader, writer)
        self.exchange = ex
        ex.tasks = [asyncio.ensure_future(self._pump(ex)), asyncio.ensure_future(self._drain(ex))]
        await self._send_json({"op": "ready", "id": xid})
        self.client.changed()

    async def _pump(self, ex: Exchange) -> None:
        """本机目标 → server。"""
        try:
            while True:
                data = await ex.reader.read(CHUNK)
                if not data:
                    break
                await ex.credit.take(len(data))
                await self._send(OP_BINARY, data)
        except (ConnectionError, OSError):
            pass
        try:
            await self._send_json({"op": "eof", "id": ex.xid})
        except (ConnectionError, OSError):
            pass

    async def _drain(self, ex: Exchange) -> None:
        """server → 本机目标。即使本机目标已经不收了，也继续消费并确认，免得对端卡住。"""
        broken = False
        while True:
            data = await ex.inbox.get()
            if not broken:
                try:
                    ex.writer.write(data)
                    await ex.writer.drain()
                except (ConnectionError, OSError):
                    broken = True
            ex.consumed += len(data)
            if ex.consumed >= ACK_EVERY:
                n, ex.consumed = ex.consumed, 0
                try:
                    await self._send_json({"op": "ack", "id": ex.xid, "n": n})
                except (ConnectionError, OSError):
                    return

    async def _end_exchange(self) -> None:
        ex, self.exchange = self.exchange, None
        if ex is None:
            return
        for task in ex.tasks:
            task.cancel()
        for task in ex.tasks:
            try:
                await task
            except BaseException:
                pass
        try:
            ex.writer.transport.abort()
        except Exception:
            pass
        self.busy = False
        self.client.changed()


def _describe(exc: BaseException) -> str:
    text = str(exc) or exc.__class__.__name__
    return text[:200]


# 连 server 时可能遇到的各种失败
CONNECT_ERRORS = (HandshakeError, OSError, asyncio.TimeoutError, ProtocolError, ssl.SSLError, ValueError)


# --------------------------------------------------------------------------------------
# 连接的维护：在 server 的每个实例上都保持几条待命连接
# --------------------------------------------------------------------------------------


class TunnelClient:
    MAX_PARALLEL_DIALS = 4

    def __init__(self, cfg: Config, local: "LocalServer"):
        self.cfg = cfg
        self.local = local
        self.links: "set[Link]" = set()
        self.instances: Dict[str, float] = {}  # server 实例 → 最近一次连上的时间
        self.worker = ""
        self.dialing = 0
        self.stopping = False
        self._wake: Optional[asyncio.Event] = None
        self._backoff = 1.0
        self._dial_after = 0.0
        self._needy_after = 0.0
        self._surplus_streak = 0
        self._last_explore = 0.0
        self._first_link_at = 0.0
        self._last_error = ""
        self._last_error_at = 0.0
        self._online = False
        tls, host, port, _ = _split_server_url(cfg.flamenco)
        self._flamenco_addr = (host, port)

    # ---- 给 Link 用 ----

    def changed(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def open_flamenco(self) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        host, port = self._flamenco_addr
        # 要比 server 等待的时间（3 秒）短，这样连不上时 server 能拿到明确的原因
        try:
            return await asyncio.wait_for(asyncio.open_connection(host, port, limit=1 << 20), 2.5)
        except asyncio.TimeoutError:
            raise OSError("本机的 Flamenco（%s:%d）没有响应" % (host, port)) from None
        except OSError as exc:
            raise OSError("连不上本机的 Flamenco（%s:%d）：%s" % (host, port, exc.strerror or exc)) from None

    async def open_local(self) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        # 用一对只在进程内可见的套接字，本机其他程序接触不到这些接口
        ours, theirs = socket.socketpair()
        threading.Thread(target=self.local.serve, args=(theirs,), daemon=True).start()
        return await asyncio.open_connection(sock=ours, limit=1 << 20)

    # ---- 状态 ----

    def summary(self) -> Dict[str, Any]:
        per: Dict[str, Dict[str, int]] = {}
        for link in self.links:
            item = per.setdefault(link.instance, {"idle": 0, "busy": 0})
            item["busy" if link.busy else "idle"] += 1
        return {"worker": self.worker, "instances": per, "links": len(self.links)}

    def _idle(self, instance: str) -> int:
        return sum(1 for item in self.links if item.instance == instance and not item.busy and not item.retiring)

    def _count(self, instance: str) -> int:
        return sum(1 for item in self.links if item.instance == instance)

    # ---- 主循环 ----

    async def run(self) -> None:
        self._wake = asyncio.Event()
        log.info("正在连接 server：%s", self.cfg.server)
        while not self.stopping:
            self._tick()
            try:
                await asyncio.wait_for(self._wake.wait(), 0.5)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
        for link in list(self.links):
            await link.close()

    def stop(self) -> None:
        self.stopping = True
        self.changed()

    def _tick(self) -> None:
        cfg = self.cfg
        now = time.monotonic()

        # 到了寿命的待命连接：先补一条新的，再关旧的，中间不留空档
        if cfg.max_age > 0:
            for link in self.links:
                if not link.busy and not link.retiring and now - link.created > link.max_age:
                    link.retiring = True
        for instance in set(item.instance for item in self.links):
            if self._idle(instance) >= cfg.conns:
                for link in list(self.links):
                    if link.instance == instance and link.retiring and not link.busy:
                        asyncio.ensure_future(link.retire())

        # 很久没有任何连接的实例视为已经下线
        alive = set(item.instance for item in self.links)
        for instance in list(self.instances):
            if instance not in alive and now - self.instances[instance] > 60:
                del self.instances[instance]

        if now < self._dial_after:
            return

        if not self.instances:
            deficit = cfg.conns
        else:
            deficit = 0
            for instance in self.instances:
                room = cfg.max_conns - self._count(instance)
                deficit += max(0, min(cfg.conns - self._idle(instance), room))
            if now < self._needy_after:
                deficit = 0

        # 隔一阵多拨一条，用来发现 server 新增的实例；刚连上时找得勤一些
        explore_every = 2.0 if now - self._first_link_at < 20 else 30.0
        explore = bool(self.instances) and deficit == 0 and now - self._last_explore > explore_every
        want = min(deficit + (1 if explore else 0), self.MAX_PARALLEL_DIALS) - self.dialing
        if want > 0 and explore:
            self._last_explore = now
        for _ in range(max(0, want)):
            self.dialing += 1
            asyncio.ensure_future(self._dial())

    async def _dial(self) -> None:
        try:
            reader, writer, headers = await ws_connect(self.cfg)
        except CONNECT_ERRORS as exc:
            self._dial_failed(connect_problem(exc))
        else:
            self._backoff = 1.0
            self._last_error = ""
            self._on_link(Link(self, reader, writer, headers))
        finally:
            self.dialing -= 1
            self.changed()

    def _dial_failed(self, message: str) -> None:
        now = time.monotonic()
        self._dial_after = now + self._backoff * random.uniform(0.8, 1.2)
        # 最多隔 10 秒重试一次：server 重启之后能尽快连回去，重新出现在看板上
        self._backoff = min(self._backoff * 2, 10.0)
        # 同一个原因不反复刷屏
        if message != self._last_error or now - self._last_error_at > 300:
            log.warning("%s；会自动重试", message)
            self._last_error = message
            self._last_error_at = now

    def _on_link(self, link: Link) -> None:
        now = time.monotonic()
        known = link.instance in self.instances
        self.instances[link.instance] = now
        if link.worker:
            self.worker = link.worker
        if self._idle(link.instance) >= self.cfg.conns:
            # 这个实例不缺连接：多出来的直接关掉
            asyncio.ensure_future(link.close())
            self._surplus_streak += 1
            if self._surplus_streak >= 8:
                # 一直拨不到缺连接的实例：歇一会儿再试
                self._surplus_streak = 0
                self._needy_after = now + 10
            return
        self._surplus_streak = 0
        self.links.add(link)
        if not self._first_link_at:
            self._first_link_at = now
        if not self._online:
            self._online = True
            where = "，这台 blender worker 的地址是 %s/w/%s" % (self.cfg.server, link.worker) if link.worker else ""
            log.info("已连上 server%s", where)
        elif not known:
            log.info("发现 server 的另一个实例，已建立连接（当前共 %d 个实例）", len(self.instances))
        asyncio.ensure_future(self._run_link(link))

    async def _run_link(self, link: Link) -> None:
        try:
            await link.run()
        finally:
            self.links.discard(link)
            if not self.links and self._online and not self.stopping:
                self._online = False
                log.warning("和 server 的连接全部断开，正在重连")
            self.changed()


# --------------------------------------------------------------------------------------
# 本机信息
# --------------------------------------------------------------------------------------

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_get_json(url: str, timeout: float = 2.0) -> Any:
    with _NO_PROXY_OPENER.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, payload: Any, timeout: float = 5.0) -> int:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with _NO_PROXY_OPENER.open(request, timeout=timeout) as resp:
        resp.read()
        return int(resp.status)


def _run(cmd: List[str], timeout: float = 20.0) -> str:
    try:
        out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False)
        return out.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def find_blender(configured: str = "") -> str:
    if configured == "none":  # 明确表示这台机器不查 Blender（测试时用）
        return ""
    candidates = [configured] if configured else []
    candidates += [
        shutil.which("blender") or "",
        "/Applications/Blender.app/Contents/MacOS/Blender",
        os.path.expanduser("~/Applications/Blender.app/Contents/MacOS/Blender"),
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def find_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for path in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", os.path.expanduser("~/.local/bin/ffmpeg")):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


_DEVICE_SCRIPT = (
    "import bpy, json\n"
    "p = bpy.context.preferences.addons['cycles'].preferences\n"
    "try:\n"
    "    p.get_devices()\n"
    "except Exception:\n"
    "    pass\n"
    "d = [{'name': x.name, 'type': x.type, 'use': bool(x.use)} for x in p.devices]\n"
    "print('BW_DEVICE_JSON=' + json.dumps({'compute_device_type': p.compute_device_type, 'devices': d}))\n"
)


def probe_render_device(blender: str) -> Optional[Dict[str, Any]]:
    """问 Blender 它的 Cycles 会用哪些设备渲染。要启动一次 Blender，需要几秒。"""
    if not blender:
        return None
    out = _run([blender, "-b", "--python-expr", _DEVICE_SCRIPT], timeout=120)
    for line in out.splitlines():
        if line.startswith("BW_DEVICE_JSON="):
            try:
                return json.loads(line[len("BW_DEVICE_JSON=") :])
            except ValueError:
                return None
    return None


def blender_version(blender: str) -> str:
    if not blender:
        return ""
    for line in _run([blender, "--version"], timeout=60).splitlines():
        if line.startswith("Blender "):
            return line.split()[1]
    return ""


def host_info() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "hostname": socket.gethostname(),
        "os": platform.platform(),
        "arch": platform.machine(),
        "cpu_count": os.cpu_count() or 0,
    }
    if sys.platform == "darwin":
        version = platform.mac_ver()[0]
        if version:
            info["os"] = "macOS " + version
        chip = _run(["sysctl", "-n", "machdep.cpu.brand_string"], 5).strip()
        model = _run(["sysctl", "-n", "hw.model"], 5).strip()
        mem = _run(["sysctl", "-n", "hw.memsize"], 5).strip()
        if chip:
            info["chip"] = chip
        if model:
            info["model"] = model
        if mem.isdigit():
            info["memory_bytes"] = int(mem)
    return info


def dir_usage(path: str) -> Tuple[int, int]:
    total = files = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            total += st.st_size
            files += 1
    return total, files


class InfoCache:
    """本机信息。启动 Blender、统计目录大小这类慢的检查在后台做，接口只读缓存。"""

    SLOW_TTL = 6 * 3600
    USAGE_TTL = 300

    def __init__(self, cfg: Config, tunnel_summary: Any = None):
        self.cfg = cfg
        self.started = time.time()
        self.tunnel_summary = tunnel_summary
        self._lock = threading.Lock()
        self._slow: Dict[str, Any] = {}
        self._slow_at = 0.0
        self._usage: Dict[str, Any] = {}
        self._usage_at = 0.0
        self._slow_running = False
        self._usage_running = False

    def _refresh_slow(self) -> None:
        try:
            blender = find_blender(self.cfg.blender)
            ffmpeg = find_ffmpeg()
            ffmpeg_version = ""
            if ffmpeg:
                first = (_run([ffmpeg, "-version"], 10).splitlines() or [""])[0]
                parts = first.split()
                ffmpeg_version = parts[2] if len(parts) > 2 and parts[0] == "ffmpeg" else ""
            slow = {
                "host": host_info(),
                "blender": {"path": blender, "version": blender_version(blender)} if blender else None,
                "render_device": probe_render_device(blender),
                "ffmpeg": {"path": ffmpeg, "version": ffmpeg_version} if ffmpeg else None,
            }
            with self._lock:
                self._slow = slow
                self._slow_at = time.time()
        finally:
            self._slow_running = False

    def _refresh_usage(self) -> None:
        try:
            usage: Dict[str, Any] = {"renders_dir": self.cfg.renders, "exists": os.path.isdir(self.cfg.renders)}
            if usage["exists"]:
                size, files = dir_usage(self.cfg.renders)
                usage["renders_bytes"] = size
                usage["renders_files"] = files
            with self._lock:
                self._usage = usage
                self._usage_at = time.time()
        finally:
            self._usage_running = False

    def warm(self, wait: bool = False, force: bool = False) -> None:
        now = time.time()
        threads = []
        with self._lock:
            if not self._slow_running and (force or now - self._slow_at > self.SLOW_TTL):
                self._slow_running = True
                threads.append(threading.Thread(target=self._refresh_slow, daemon=True))
            if not self._usage_running and (force or now - self._usage_at > self.USAGE_TTL):
                self._usage_running = True
                threads.append(threading.Thread(target=self._refresh_usage, daemon=True))
        for t in threads:
            t.start()
        if wait:
            for t in threads:
                t.join()

    def flamenco(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {"url": self.cfg.flamenco, "up": False}
        try:
            version = _http_get_json(self.cfg.flamenco + "/api/v3/version")
            result["up"] = True
            result["version"] = version.get("version", "")
            workers = _http_get_json(self.cfg.flamenco + "/api/v3/worker-mgt/workers").get("workers") or []
            result["workers"] = [{"name": w.get("name", ""), "status": w.get("status", "")} for w in workers]
        except Exception:
            pass
        return result

    def get(self, refresh: bool = False, wait: bool = False) -> Dict[str, Any]:
        self.warm(wait=wait, force=refresh)
        with self._lock:
            slow = dict(self._slow)
            usage = dict(self._usage)
            pending = [name for name, flag in (("slow", self._slow_running), ("usage", self._usage_running)) if flag]
        storage: Dict[str, Any] = dict(usage) if usage else {"renders_dir": self.cfg.renders}
        try:
            probe = self.cfg.renders if os.path.isdir(self.cfg.renders) else os.path.dirname(self.cfg.renders) or "/"
            du = shutil.disk_usage(probe)
            storage["total_bytes"] = du.total
            storage["free_bytes"] = du.free
        except OSError:
            pass
        info: Dict[str, Any] = {
            "daemon": {
                "version": VERSION,
                "protocol": PROTOCOL,
                "python": platform.python_version(),
                "name": self.cfg.name,
                "started_at": int(self.started),
                "uptime_seconds": int(time.time() - self.started),
            },
            "host": slow.get("host") or host_info(),
            "blender": slow.get("blender"),
            "render_device": slow.get("render_device"),
            "ffmpeg": slow.get("ffmpeg"),
            "flamenco": self.flamenco(),
            "storage": storage,
            "retention_days": self.cfg.retention_days,
            "pending": pending,
        }
        if self.tunnel_summary is not None:
            try:
                info["tunnel"] = self.tunnel_summary()
            except Exception:
                pass
        return info


# --------------------------------------------------------------------------------------
# 清理过期的渲染结果
# --------------------------------------------------------------------------------------


class CleanupError(Exception):
    pass


def plan_cleanup(renders_dir: str, days: int, now: Optional[float] = None) -> Dict[str, Any]:
    """找出最后修改时间早于 days 天前的文件。只接受名为 renders 的目录，防止配置写错时删到别处。"""
    if days < 1:
        raise CleanupError("保留天数至少为 1")
    if not os.path.isdir(renders_dir):
        raise CleanupError("目录不存在：%s" % renders_dir)
    root = os.path.realpath(renders_dir)
    if os.path.basename(root) != "renders":
        raise CleanupError("为安全起见，只清理名为 renders 的目录，收到：%s" % root)
    cutoff = (time.time() if now is None else now) - days * 86400
    files: List[str] = []
    total = 0
    dirs: Dict[str, int] = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if not os.path.isfile(path) or os.path.islink(path) or st.st_mtime >= cutoff:
                continue
            files.append(path)
            total += st.st_size
            rel = os.path.relpath(dirpath, root)
            dirs[rel] = dirs.get(rel, 0) + 1
    return {
        "root": root,
        "days": days,
        "count": len(files),
        "bytes": total,
        "dirs": [{"path": d, "files": n} for d, n in sorted(dirs.items())[:200]],
        "_files": files,
    }


def run_cleanup(renders_dir: str, days: int, now: Optional[float] = None) -> Dict[str, Any]:
    plan = plan_cleanup(renders_dir, days, now)
    root = plan["root"]
    deleted = freed = 0
    for path in plan.pop("_files"):
        try:
            size = os.lstat(path).st_size
            os.remove(path)
        except OSError:
            continue
        deleted += 1
        freed += size
    # 删空的目录一并清掉，但保留 renders 本身和它下面的第一层目录（通常是每个人的目录）
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        rel = os.path.relpath(dirpath, root)
        if rel == "." or os.sep not in rel:
            continue
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
        except OSError:
            pass
    plan.update({"deleted": deleted, "freed_bytes": freed})
    return plan


# --------------------------------------------------------------------------------------
# 本机接口：渲染结果只读浏览（/_renders/）和管理用的 /_worker/
# 这些接口不监听任何端口，只能经由隧道访问。
# --------------------------------------------------------------------------------------

_INDEX_CSS = (
    "body{font:15px/1.6 -apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
    "margin:2rem auto;max-width:60rem;padding:0 1rem;color:#1c2430;background:#fff}"
    "a{color:#0b6bcb;text-decoration:none}a:hover{text-decoration:underline}"
    "table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.4rem .6rem;"
    "border-bottom:1px solid #e3e7ee}td.n,th.n{text-align:right;white-space:nowrap}"
    ".tools{margin:.5rem 0 1rem}.muted{color:#66707f}"
    "@media(prefers-color-scheme:dark){body{background:#14181f;color:#dde3ec}a{color:#6fb3ff}"
    "th,td{border-color:#2a313c}.muted{color:#97a1b0}}"
)


def _human_size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024
    return "%d B" % n


class LocalServer:
    def __init__(self, cfg: Config, info: InfoCache):
        self.cfg = cfg
        self.info = info

    def serve(self, sock: socket.socket) -> None:
        try:
            LocalHandler(sock, ("tunnel", 0), self)  # type: ignore[arg-type]
        except Exception:
            pass
        finally:
            _linger(sock)
            try:
                sock.close()
            except OSError:
                pass


def _linger(sock: socket.socket, seconds: float = 5.0, limit: int = 16 * 1024 * 1024) -> None:
    """应答发完之后，先只关掉发送方向，把对端还在发的数据（没读的请求体）读掉，再关闭。

    带着没读的数据直接关闭的话，对端接着写就会出错，连同已经发出、它还没来得及读的应答一起丢掉：
    表现为偶尔收不到“渲染结果只读”这样的应答，而是一个 502。
    """
    try:
        sock.shutdown(socket.SHUT_WR)
        sock.settimeout(seconds)
        deadline = time.monotonic() + seconds
        while limit > 0 and time.monotonic() < deadline:
            chunk = sock.recv(65536)
            if not chunk:
                break
            limit -= len(chunk)
    except OSError:
        pass


class LocalHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "bw-daemon/" + VERSION
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:  # 不往标准错误刷访问日志
        log.debug("local %s", fmt % args)

    # ---- 分发 ----

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def _dispatch(self, method: str) -> None:
        self.close_connection = True
        parts = urllib.parse.urlsplit(self.path)
        try:
            path = urllib.parse.unquote(parts.path, errors="strict")
        except UnicodeDecodeError:
            return self._text(400, "地址里有无法识别的字符")
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        try:
            if path == "/_renders" or path.startswith("/_renders/"):
                if method not in ("GET", "HEAD"):
                    return self._text(405, "渲染结果只读", {"Allow": "GET, HEAD"})
                return self._renders(parts.path, path[len("/_renders") :], query, method == "HEAD")
            if path == "/_worker/healthz" and method in ("GET", "HEAD"):
                return self._healthz()
            if path == "/_worker/info" and method == "GET":
                return self._json(200, self.server.info.get(refresh="refresh" in query))  # type: ignore[attr-defined]
            if path == "/_worker/cleanup" and method in ("GET", "POST"):
                return self._cleanup(query, method == "POST")
            self._text(404, "没有这个地址")
        except (BrokenPipeError, ConnectionError):
            pass

    # ---- 输出 ----

    def _send(self, status: int, body: bytes, ctype: str, headers: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _text(self, status: int, message: str, headers: Optional[Dict[str, str]] = None) -> None:
        self._send(status, (message + "\n").encode("utf-8"), "text/plain; charset=utf-8", headers)

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    # ---- /_worker/ ----

    def _healthz(self) -> None:
        srv: LocalServer = self.server  # type: ignore[assignment]
        info = srv.info
        flamenco = info.flamenco()
        with info._lock:
            blender = (info._slow.get("blender") or {}).get("version", "")
        self._json(
            200,
            {
                "daemon": "ok",
                "version": VERSION,
                "name": srv.cfg.name,
                "flamenco": "up" if flamenco["up"] else "down",
                "flamenco_version": flamenco.get("version", ""),
                "blender": blender,
                "renders_dir": srv.cfg.renders,
            },
        )

    def _cleanup(self, query: Dict[str, List[str]], delete: bool) -> None:
        srv: LocalServer = self.server  # type: ignore[assignment]
        raw = (query.get("days") or [str(srv.cfg.retention_days or "")])[0]
        if not raw.isdigit() or int(raw) < 1:
            return self._json(400, {"error": "days 必须是不小于 1 的整数"})
        try:
            result = run_cleanup(srv.cfg.renders, int(raw)) if delete else plan_cleanup(srv.cfg.renders, int(raw))
        except CleanupError as exc:
            return self._json(409, {"error": str(exc)})
        result.pop("_files", None)
        if delete:
            log.info("清理渲染结果：删除 %d 个文件，释放 %s", result["deleted"], _human_size(result["freed_bytes"]))
            srv.info.warm(force=True)
        self._json(200, result)

    # ---- /_renders/ ----

    def _resolve(self, rel: str) -> Optional[str]:
        """把请求的相对路径换成磁盘路径。隐藏文件、越出目录的路径和指到目录外的软链接都算不存在。"""
        srv: LocalServer = self.server  # type: ignore[assignment]
        if not os.path.isdir(srv.cfg.renders):
            return None
        root = os.path.realpath(srv.cfg.renders)
        parts = [p for p in rel.split("/") if p]
        if any(p == ".." or p.startswith(".") or "\x00" in p or "\\" in p for p in parts):
            return None
        target = os.path.realpath(os.path.join(root, *parts))
        if target != root and not target.startswith(root + os.sep):
            return None
        return target if os.path.exists(target) else None

    def _visible(self, directory: str, root: str) -> List[Tuple[str, str, os.stat_result]]:
        entries = []
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            return []
        for name in names:
            if name.startswith("."):
                continue
            path = os.path.realpath(os.path.join(directory, name))
            if path != root and not path.startswith(root + os.sep):
                continue
            try:
                entries.append((name, path, os.stat(path)))
            except OSError:
                continue
        return entries

    def _walk(self, directory: str, root: str, prefix: str = "") -> List[Tuple[str, str, int]]:
        found: List[Tuple[str, str, int]] = []
        for name, path, st in self._visible(directory, root):
            rel = prefix + name
            if os.path.isdir(path):
                found.extend(self._walk(path, root, rel + "/"))
            elif os.path.isfile(path):
                found.append((rel, path, st.st_size))
        return found

    def _renders(self, raw_path: str, rel: str, query: Dict[str, List[str]], head: bool) -> None:
        srv: LocalServer = self.server  # type: ignore[assignment]
        target = self._resolve(rel)
        if target is None:
            return self._text(404, "没有这个文件或目录")
        root = os.path.realpath(srv.cfg.renders)
        if os.path.isdir(target):
            if not raw_path.endswith("/"):
                # 用相对地址跳转，这样不管前面有没有 /w/<名字> 前缀都对
                last = raw_path.rsplit("/", 1)[-1]
                suffix = ("?" + urllib.parse.urlsplit(self.path).query) if "?" in self.path else ""
                self.send_response(301)
                self.send_header("Location", last + "/" + suffix)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if "zip" in query:
                return self._zip(target, root, head)
            if (query.get("format") or [""])[0] == "text":
                lines = ["%d\t%s" % (size, name) for name, _path, size in self._walk(target, root)]
                body = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
                return self._send(200, body, "text/plain; charset=utf-8")
            return self._index(target, root, rel)
        return self._file(target, query, head)

    def _index(self, directory: str, root: str, rel: str) -> None:
        shown = "/" + "/".join(p for p in rel.split("/") if p)
        rows = []
        if directory != root:
            rows.append('<tr><td><a href="../">../</a></td><td class="n"></td><td class="n"></td></tr>')
        for name, path, st in self._visible(directory, root):
            is_dir = os.path.isdir(path)
            href = urllib.parse.quote(name) + ("/" if is_dir else "")
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            rows.append(
                '<tr><td><a href="%s">%s%s</a></td><td class="n">%s</td><td class="n">%s</td></tr>'
                % (href, html.escape(name), "/" if is_dir else "", "" if is_dir else _human_size(st.st_size), when)
            )
        if len(rows) <= (1 if directory != root else 0):
            rows.append('<tr><td colspan="3" class="muted">这个目录是空的</td></tr>')
        page = (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>渲染结果 %s</title><style>%s</style></head><body>"
            '<h1>渲染结果 <span class="muted">%s</span></h1>'
            '<p class="tools"><a href="?zip">打包下载这个目录（zip）</a>'
            '　<a href="?format=text">文件清单（纯文本）</a></p>'
            '<table><thead><tr><th>名称</th><th class="n">大小</th><th class="n">修改时间</th></tr></thead>'
            "<tbody>%s</tbody></table>"
            '<p class="muted">%s 上的渲染结果，只读。</p></body></html>'
        ) % (
            html.escape(shown),
            _INDEX_CSS,
            html.escape(shown),
            "".join(rows),
            html.escape(self.server.cfg.name),
        )  # type: ignore[attr-defined]
        self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

    def _zip(self, directory: str, root: str, head: bool) -> None:
        name = os.path.basename(directory) or "renders"
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s.zip" % urllib.parse.quote(name))
        self.send_header("Connection", "close")
        self.end_headers()
        if head:
            return
        # 只打包不压缩：图片和视频本身已经压缩过，再压一遍只会更慢
        with zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_STORED, allowZip64=True) as archive:  # type: ignore[arg-type]
            for rel, path, _size in self._walk(directory, root):
                try:
                    info = zipfile.ZipInfo.from_file(path, rel)
                    with open(path, "rb") as src, archive.open(info, "w", force_zip64=True) as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                except OSError:
                    continue

    def _file(self, path: str, query: Dict[str, List[str]], head: bool) -> None:
        try:
            st = os.stat(path)
            fh = open(path, "rb")
        except OSError:
            return self._text(404, "没有这个文件或目录")
        with fh:
            size = st.st_size
            start, end, status = 0, size - 1, 200
            rng = self.headers.get("Range")
            if rng:
                parsed = _parse_range(rng, size)
                if parsed is None:
                    return self._send(416, b"", "text/plain; charset=utf-8", {"Content-Range": "bytes */%d" % size})
                start, end = parsed
                status = 206
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Last-Modified", email.utils.formatdate(st.st_mtime, usegmt=True))
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            if "download" in query:
                quoted = urllib.parse.quote(os.path.basename(path))
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % quoted)
            self.send_header("Connection", "close")
            self.end_headers()
            if head:
                return
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def _parse_range(header: str, size: int) -> Optional[Tuple[int, int]]:
    """只支持单段 bytes 范围，够断点续传用。不合法或超出范围时返回 None。"""
    if not header.startswith("bytes=") or "," in header:
        return None
    first, sep, last = header[len("bytes=") :].strip().partition("-")
    if not sep:
        return None
    try:
        if first == "":
            n = int(last)
            if n <= 0:
                return None
            return max(0, size - n), size - 1
        start = int(first)
        end = int(last) if last else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return None
    return start, min(end, size - 1)


# --------------------------------------------------------------------------------------
# 命令行
# --------------------------------------------------------------------------------------


REVIVE_EVERY = 30.0  # 每隔这么久看一次本机的 Flamenco Worker
REVIVE_GAP = 120.0  # 对同一个 Worker，两次处理之间至少隔这么久


def revive_workers(flamenco: str, asked: Dict[str, float], now: Optional[float] = None) -> List[str]:
    """把卡在 error 状态的 Flamenco Worker 叫回来，返回这次请求唤醒的 Worker 名字。

    Flamenco Manager 一分钟没见到 Worker 就把它标成 error，之后不再给它派任务，Worker 自己也不会恢复。
    在 3.9.3 上实际遇到过：Manager 一次内部超时让 Worker 取任务失败，Worker 等一分钟再问，正好超过这个时限，
    渲染到一半的任务就此停住。Manager 提供了“请求 Worker 改变状态”的接口，Worker 下次取任务时会照做。

    只处理 error。asleep 是有人让它休息，offline 是进程退出了，都不去动；已经有人请求了别的状态时也不覆盖。
    """
    now = time.time() if now is None else now
    base = flamenco.rstrip("/") + "/api/v3/worker-mgt/workers"
    workers = _http_get_json(base, timeout=5.0).get("workers") or []
    stuck = {str(w.get("id") or ""): str(w.get("name") or "") for w in workers if w.get("status") == "error"}
    for worker_id in [key for key in asked if key not in stuck]:
        del asked[worker_id]  # 已经恢复；下次再出事要重新处理
    revived: List[str] = []
    for worker_id, name in stuck.items():
        if not worker_id or now - asked.get(worker_id, 0.0) < REVIVE_GAP:
            continue
        url = base + "/" + urllib.parse.quote(worker_id, safe="")
        pending = (_http_get_json(url, timeout=5.0).get("status_change") or {}).get("status")
        if not pending:
            _http_post_json(url + "/setstatus", {"status": "awake", "is_lazy": False})
            revived.append(name or worker_id)
        asked[worker_id] = now
    return revived


def _revive_loop(cfg: Config, stop: threading.Event) -> None:
    """常驻时定期看一眼本机的 Flamenco Worker，卡在 error 的就请求唤醒。"""
    asked: Dict[str, float] = {}
    complained = 0.0
    while not stop.wait(REVIVE_EVERY):
        try:
            for name in revive_workers(cfg.flamenco, asked):
                log.warning(
                    "Flamenco Worker %s 被 Manager 标成了 error（多半是一次超时），已请求唤醒；"
                    "它下次取任务时恢复，一般不超过一分钟。一直不恢复就查看 Flamenco Worker 的日志",
                    name,
                )
        except urllib.error.HTTPError as exc:  # Manager 在，但拒绝了请求：值得让人知道，又不能每半分钟刷一行
            if time.time() - complained >= 600:
                complained = time.time()
                log.warning("请求唤醒 Flamenco Worker 没有成功（Manager 回答 HTTP %d），之后会继续尝试", exc.code)
        except Exception as exc:  # Flamenco 没起来之类的情况，不能影响转发
            log.debug("检查 Flamenco Worker 状态没有成功：%s", _describe(exc))


def _cleanup_loop(cfg: Config, stop: threading.Event) -> None:
    """常驻时每天清理一次过期的渲染结果。启动后先等一小时，避开刚开机的忙乱。"""
    if stop.wait(3600):
        return
    while True:
        try:
            result = run_cleanup(cfg.renders, cfg.retention_days)
            log.info(
                "定期清理：保留 %d 天，删除 %d 个文件，释放 %s",
                cfg.retention_days,
                result["deleted"],
                _human_size(result["freed_bytes"]),
            )
        except CleanupError as exc:
            log.warning("定期清理没有执行：%s", exc)
        except Exception as exc:  # 清理失败不能影响转发
            log.warning("定期清理出错：%s", _describe(exc))
        if stop.wait(24 * 3600):
            return


async def _serve(cfg: Config) -> None:
    info = InfoCache(cfg)
    client = TunnelClient(cfg, LocalServer(cfg, info))
    info.tunnel_summary = client.summary
    info.warm()

    stop_background = threading.Event()
    if cfg.retention_days > 0:
        threading.Thread(target=_cleanup_loop, args=(cfg, stop_background), daemon=True).start()
    threading.Thread(target=_revive_loop, args=(cfg, stop_background), daemon=True).start()

    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, client.stop)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await client.run()
    finally:
        stop_background.set()


def cmd_run(args: argparse.Namespace) -> int:
    cfg = build_config(args)
    if not cfg.server:
        print("错误：没有配置 server 的地址（BW_SERVER_URL 或 --server）", file=sys.stderr)
        return 2
    if len(cfg.token) < 16:
        print("错误：没有配置加入口令，或口令少于 16 个字符（BW_TOKEN 或 BW_TOKEN_FILE）", file=sys.stderr)
        return 2
    try:
        _split_server_url(cfg.server)
        _split_server_url(cfg.flamenco)
    except ValueError as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 2
    log.info(
        "bw-daemon %s 启动：名字 %s，本机 Flamenco %s，渲染结果目录 %s", VERSION, cfg.name, cfg.flamenco, cfg.renders
    )
    try:
        asyncio.run(_serve(cfg))
    except KeyboardInterrupt:
        pass
    log.info("已停止")
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    cfg = build_config(args)
    info = InfoCache(cfg).get(wait=True)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


_GPU_HINT = (
    "打开 Blender → 偏好设置 → 系统 → Cycles 渲染设备，选 Metal 并勾选 GPU。"
    "要用运行渲染服务的这个系统账户来设置，换了账户不生效"
)


def _connect_hint(exc: BaseException) -> str:
    if isinstance(exc, HandshakeError):
        if exc.status == 401:
            return "核对这台的 BW_TOKEN 和 server 上的 BW_TOKEN 是不是同一个值"
        if exc.status == 409:
            return "给这台换一个名字：改 BW_WORKER_NAME 之后重启 daemon"
        if exc.status == 503:
            return "请管理员检查 server 的配置"
        if exc.status == 400:
            return "从 server 重新下载 bw_daemon.py（<server 地址>/_dl/bw_daemon.py）"
        return "核对 BW_SERVER_URL；地址没错的话，是 server 前面的网关没有把 WebSocket 连接转过去"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return ""
    return "确认 BW_SERVER_URL 没写错，并且这台机器访问得到 server 的地址和端口"


def run_check(cfg: Config) -> List[Tuple[str, str, str]]:
    """把一台 blender worker 要具备的条件逐项查一遍，每项返回（结果，说明，怎么办）。

    结果是 pass、warn 或 fail。一项失败不影响其他项照常检查。
    """
    items: List[Tuple[str, str, str]] = []

    def add(level: str, text: str, hint: str = "") -> None:
        items.append((level, text, hint))

    info = InfoCache(cfg).get(wait=True)

    blender = info.get("blender")
    if blender and blender.get("version"):
        add("pass", "Blender %s（%s）" % (blender["version"], blender["path"]))
        device = info.get("render_device")
        used = [d.get("name", "") for d in (device or {}).get("devices", []) if d.get("use") and d.get("type") != "CPU"]
        if used:
            add("pass", "Cycles 用 GPU 渲染：%s" % "、".join(used))
        elif device:
            add("warn", "Cycles 没有启用 GPU（当前设置：%s）" % (device.get("compute_device_type") or "无"), _GPU_HINT)
        else:
            add("warn", "读不到 Blender 的 Cycles 渲染设备设置", _GPU_HINT)
    elif blender:
        add("fail", "Blender 启动不了：%s" % blender["path"], "在这台机器上手动打开一次 Blender，确认它能正常启动")
    else:
        add(
            "fail", "找不到 Blender", "安装和团队主次版本一致的 Blender；装在别处时用 BW_BLENDER_BIN 指向它的可执行文件"
        )

    ffmpeg = info.get("ffmpeg")
    if ffmpeg:
        add("pass", "FFmpeg %s（%s）" % (ffmpeg.get("version") or "版本未知", ffmpeg["path"]))
    else:
        add("warn", "找不到 FFmpeg：任务最后合成预览视频的那一步做不了", "安装 FFmpeg，并确认 Flamenco Worker 找得到它")

    flamenco = info["flamenco"]
    if flamenco.get("up"):
        add("pass", "Flamenco Manager %s（%s）" % (flamenco.get("version") or "版本未知", flamenco["url"]))
        workers = flamenco.get("workers") or []
        ready = [w["name"] for w in workers if w.get("status") in ("awake", "starting")]
        if ready:
            add("pass", "Flamenco Worker 在线：%s" % "、".join(ready))
        else:
            seen = "、".join("%s（%s）" % (w["name"], w["status"]) for w in workers) or "一个也没有登记"
            if any(w.get("status") == "error" for w in workers):
                hint = "error 是 Manager 一分钟没见到 Worker 时标上的；常驻的 daemon 会自动请求唤醒，一两分钟后再检查一次。一直不恢复就查看 Flamenco Worker 的日志"
            else:
                hint = "启动 Flamenco Worker，或查看它的日志"
            add("fail", "没有在线的 Flamenco Worker（现在：%s）" % seen, hint)
    else:
        add(
            "fail",
            "本机的 Flamenco Manager 没有响应（%s）" % flamenco["url"],
            "确认 Flamenco Manager 已经启动；它监听的不是这个地址时改 BW_FLAMENCO_URL",
        )

    storage = info["storage"]
    if not os.path.isdir(cfg.renders):
        add(
            "fail",
            "渲染结果目录不存在：%s" % cfg.renders,
            "创建这个目录，或把 BW_RENDERS_DIR 改成 Flamenco 实际输出的位置",
        )
    elif not os.access(cfg.renders, os.W_OK | os.X_OK):
        add("fail", "渲染结果目录不可写：%s" % cfg.renders, "让运行渲染服务的账户对这个目录有读写权限")
    else:
        free = storage.get("free_bytes")
        text = "渲染结果目录：%s" % cfg.renders
        if free is None:
            add("pass", text)
        elif free < 50 * 1024**3:
            add("warn", "%s，磁盘只剩 %s" % (text, _human_size(free)), "清理旧的渲染结果，或调小 BW_RETENTION_DAYS")
        else:
            add("pass", "%s，磁盘剩余 %s" % (text, _human_size(free)))
    if cfg.retention_days > 0:
        add("pass", "渲染结果保留 %d 天，过期的每天自动清理一次" % cfg.retention_days)
    else:
        add("warn", "没有开启自动清理，渲染结果会一直留在磁盘上", "需要自动清理时设置 BW_RETENTION_DAYS，例如 30")

    if not cfg.server:
        add("fail", "没有配置 server 的地址（BW_SERVER_URL）", "填 server 的地址，例如 http://render.example.internal")
    elif len(cfg.token) < 16:
        add(
            "fail",
            "没有配置加入口令，或口令少于 16 个字符（BW_TOKEN）",
            "口令就是 server 上配置的 BW_TOKEN，各台 blender worker 都填同一个值",
        )
    else:
        try:
            _split_server_url(cfg.server)
            answer = asyncio.run(probe(cfg))
        except CONNECT_ERRORS as exc:
            add("fail", connect_problem(exc), _connect_hint(exc))
        else:
            address = "%s/w/%s" % (cfg.server, answer["worker"]) if answer["worker"] else "未知"
            state = "现在在线" if answer.get("online") else "daemon 启动后就会出现在看板上"
            add(
                "pass", "连上了 server %s，口令有效。这台 blender worker 的地址是 %s，%s" % (cfg.server, address, state)
            )
    return items


def cmd_check(args: argparse.Namespace) -> int:
    cfg = build_config(args)
    color = sys.stdout.isatty()
    brief = bool(getattr(args, "items_only", False))  # 只要逐项结果：给别的脚本拼进自己的输出用
    labels = {"pass": ("通过", "32"), "warn": ("注意", "33"), "fail": ("失败", "31")}
    if not brief:
        print("检查这台 blender worker（bw-daemon %s，名字：%s）" % (VERSION, cfg.name))
        if color:
            print("正在检查（要启动一次 Blender 查渲染设备，需要几秒）……", end="", flush=True)
    items = run_check(cfg)
    if not brief:
        print("\r\033[K" if color else "", end="")
        print()
    for level, text, hint in items:
        label, code = labels[level]
        print("  %s  %s" % ("\033[%sm%s\033[0m" % (code, label) if color else label, text))
        if hint:
            print("        → %s" % hint)
    fails = sum(1 for level, _, _ in items if level == "fail")
    warns = sum(1 for level, _, _ in items if level == "warn")
    if brief:
        return 1 if fails else 0
    print()
    if fails:
        print("有 %d 项失败，%d 项需要注意。" % (fails, warns))
        return 1
    print("全部通过，%d 项需要注意。" % warns if warns else "全部通过。")
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    cfg = build_config(args)
    days = args.days if args.days is not None else (cfg.retention_days or 30)
    try:
        result = run_cleanup(cfg.renders, days) if args.delete else plan_cleanup(cfg.renders, days)
    except CleanupError as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 1
    result.pop("_files", None)
    mode = "删除模式" if args.delete else "预览模式"
    print("目录 %s，保留 %d 天，%s" % (result["root"], days, mode))
    print("过期文件 %d 个，约 %s" % (result["count"], _human_size(result["bytes"])))
    if result["count"] and not args.delete:
        print("涉及的目录（前 50 个）：")
        for item in result["dirs"][:50]:
            print("  %s（%d 个文件）" % (item["path"], item["files"]))
        print("以上只是预览。确认后加 --delete 执行。")
    if args.delete:
        print("已删除 %d 个文件，释放 %s。" % (result["deleted"], _human_size(result["freed_bytes"])))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bw_daemon.py", description="blender worker 上的常驻程序")
    sub = parser.add_subparsers(dest="command")

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--env-file", help="KEY=VALUE 形式的配置文件")
        p.add_argument("--renders", help="渲染结果目录")
        p.add_argument("--flamenco", help="本机 Flamenco Manager 的地址")
        p.add_argument("--blender", help="Blender 可执行文件")
        p.add_argument("--name", help="这台的名字，同一个 server 上不能和别的机器重名")
        p.add_argument("--retention-days", dest="retention_days", help="渲染结果保留天数，0 表示不自动清理")

    def connection(p: argparse.ArgumentParser) -> None:
        p.add_argument("--server", help="server 的地址")
        p.add_argument("--token", help="加入口令（更建议用 --token-file）")
        p.add_argument("--token-file", dest="token_file", help="存加入口令的文件")
        p.add_argument("--id-file", dest="id_file", help="存这台机器编号的文件")
        p.add_argument("--ca-file", dest="ca_file", help="校验 server 证书用的 CA 证书文件（PEM）")
        p.add_argument("--insecure", action="store_const", const="1", help="不校验 server 的证书")

    run = sub.add_parser("run", help="常驻运行")
    common(run)
    connection(run)
    run.add_argument("--conns", help="在 server 的每个实例上保持几条待命连接")
    run.add_argument("-v", "--verbose", action="store_true")
    run.set_defaults(func=cmd_run)

    check = sub.add_parser("check", help="逐项检查这台机器和到 server 的连接，查完就退出")
    common(check)
    connection(check)
    check.add_argument("--items-only", dest="items_only", action="store_true", help="只输出逐项结果，不要标题和总结")
    check.set_defaults(func=cmd_check)

    info = sub.add_parser("info", help="打印本机信息")
    common(info)
    info.set_defaults(func=cmd_info)

    cleanup = sub.add_parser("cleanup", help="清理过期的渲染结果（默认只预览）")
    common(cleanup)
    cleanup.add_argument("--days", type=int, help="保留天数，默认取配置里的值，没有配置时为 30")
    cleanup.add_argument("--delete", action="store_true", help="真正删除")
    cleanup.set_defaults(func=cmd_cleanup)

    version = sub.add_parser("version", help="打印版本")
    version.set_defaults(func=lambda _args: print(VERSION) or 0)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(asctime)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
