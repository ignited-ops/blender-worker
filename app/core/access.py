"""访问控制：按来源网段放行，以及从请求里取出口令、判断请求是不是别的网站发来的。

Flamenco 自己没有登录，并且会执行 .blend 里带的脚本，所以默认谁都不放行，必须明确写出允许的网段。
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any, Iterable, Union
from urllib.parse import urlsplit

Network = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]


def parse_networks(text: str) -> list[Network]:
    networks: list[Network] = []
    for item in re.split(r"[,\s]+", text.strip()):
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError as exc:
            raise ValueError(f"允许访问的网段写得不对：{item}") from exc
    return networks


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(value.strip().strip("[]"))
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_loopback(value: str) -> bool:
    ip = _parse_ip(value)
    return ip is not None and ip.is_loopback


class Access:
    def __init__(self, allow: str, trusted_hops: int = 0):
        self.error = ""
        try:
            self.networks = parse_networks(allow)
        except ValueError as exc:
            # 配置写错时一律不放行，并把原因留给状态页和日志
            self.networks = []
            self.error = str(exc)
        self.trusted_hops = trusted_hops

    @property
    def configured(self) -> bool:
        return bool(self.networks)

    def client_ip(self, scope: dict[str, Any]) -> str:
        """请求来自哪个地址。只有声明了可信代理的层数，才会去看 X-Forwarded-For，而且只取代理自己追加的那一段。"""
        client = scope.get("client")
        peer = client[0] if client else ""
        if self.trusted_hops <= 0:
            return peer
        forwarded: list[str] = []
        for name, value in scope.get("headers") or []:
            if name == b"x-forwarded-for":
                forwarded.extend(part.strip() for part in value.decode("latin-1").split(","))
        forwarded = [part for part in forwarded if part]
        if len(forwarded) >= self.trusted_hops:
            return forwarded[-self.trusted_hops]
        return peer

    def scheme(self, scope: dict[str, Any]) -> str:
        """对外是 http 还是 https。前面有可信代理（通常由它终结 TLS）时，以它给的 X-Forwarded-Proto 为准。"""
        scheme = str(scope.get("scheme") or "http")
        scheme = {"ws": "http", "wss": "https"}.get(scheme, scheme)
        if self.trusted_hops > 0:
            for name, value in scope.get("headers") or []:
                if name == b"x-forwarded-proto":
                    claimed = value.decode("latin-1").split(",")[-1].strip().lower()
                    if claimed in ("http", "https"):
                        return claimed
        return scheme

    def allowed(self, ip: str) -> bool:
        addr = _parse_ip(ip)
        if addr is None:
            return False
        return any(addr.version == net.version and addr in net for net in self.networks)

    def describe(self) -> str:
        return ", ".join(str(net) for net in self.networks)


def bearer_token(headers: Iterable[tuple[bytes, bytes]]) -> str:
    for name, value in headers:
        if name == b"authorization":
            text = value.decode("latin-1").strip()
            if text[:7].lower() == "bearer ":
                return text[7:].strip()
    return ""


def parse_origins(text: str) -> set[str]:
    return {item.strip().rstrip("/").lower() for item in re.split(r"[,\s]+", text) if item.strip()}


def cross_site_origin(scope: dict[str, Any], allowed: set[str], public_url: str = "") -> str:
    """请求如果是别的网站上的页面发出的，返回那个网站的地址；否则返回空串。

    放行名单是按网段的，而成员的浏览器就在网段里：不拦的话，成员打开的任意网页都能借他的浏览器来操作。
    命令行、脚本和 Blender 插件不带 Origin，不受影响；本服务自己的页面发出的请求来源和访问的主机一致，也不受影响。
    """
    origin = ""
    host = ""
    for name, value in scope.get("headers") or []:
        if name == b"origin":
            origin = value.decode("latin-1").strip().rstrip("/").lower()
        elif name == b"host":
            host = value.decode("latin-1").strip().lower()
    if not origin:
        return ""
    if "*" in allowed or origin in allowed:
        return ""
    netloc = urlsplit(origin).netloc
    same = {host}
    if public_url:
        same.add(urlsplit(public_url).netloc.lower())
    same.discard("")
    if netloc and netloc in same:
        return ""
    return origin
