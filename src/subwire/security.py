"""Security policy: the gate every request passes through before execution.

The threat model is a prompt-injected or confused agent issuing requests the
operator did not intend. This module makes the allow/deny decision *explicit and
selective*: a homelab tool must reach internal hosts on purpose, so we cannot
simply block all private addresses. Instead we block the one thing nobody's
homelab needs (cloud metadata) by default, give the operator allow/deny globs,
and gate scheme and method.

Evaluation order (first decisive rule wins):
  1. deny_hosts glob match            -> DENY
  2. scheme http but allow_http=False -> DENY
  3. method not permitted             -> DENY
  4. address classification           -> ALLOW/DENY per policy

The client calls `check` for every hop of a redirect chain, not only the first
URL. URLs are parsed with httpx, the same parser that sends the request, so the
policy and the request can never disagree about which host is meant.
"""

from __future__ import annotations

import asyncio
import fnmatch
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import unquote

import httpx

from .config import Config, Target

# Link-local / cloud-metadata ranges. 169.254.0.0/16 covers the canonical
# 169.254.169.254 AWS/GCP/Azure metadata IP; fd00:ec2::254 is the IPv6 form.
_METADATA_NETS = [
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fd00:ec2::/32"),
]

_LAN_SUFFIXES = (".home.lan", ".lan", ".local", ".internal")

_DEFAULT_PORTS = {"http": 80, "https": 443}


class PolicyError(PermissionError):
    """Raised when a request is refused by the security policy."""


@dataclass
class Decision:
    allowed: bool
    reason: str


def origin(url: httpx.URL) -> tuple[str, str, int | None]:
    """(scheme, host, port) with the default port filled in."""
    host = url.host.lower().rstrip(".")
    return url.scheme, host, url.port or _DEFAULT_PORTS.get(url.scheme)


class SecurityPolicy:
    def __init__(self, config: Config):
        self.cfg = config
        self.sec = config.security
        self.defaults = config.defaults

    # -- public API -----------------------------------------------------------

    def permitted_methods(self, target_methods: list[str] | None) -> set[str]:
        """Effective method set = read_only gate ∩ target allowlist."""
        all_methods = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
        if self.defaults.read_only:
            base = {"GET", "HEAD", "OPTIONS"}
        else:
            base = set(all_methods)
        if target_methods is not None:
            base &= {m.upper() for m in target_methods}
        return base

    def targets_at(self, url: httpx.URL) -> list[Target]:
        """Configured targets whose base_url covers this address."""
        found = []
        for target in self.cfg.targets.values():
            if not target.base_url:
                continue
            base = httpx.URL(target.base_url)
            prefix = unquote(base.path).rstrip("/")
            path = unquote(url.path)
            if origin(base) == origin(url) and (
                path == prefix or path.startswith(prefix + "/")
            ):
                found.append(target)
        return found

    async def check(self, url: httpx.URL, method: str, target: Target | None) -> None:
        """Raise PolicyError if the request is not permitted. Otherwise return."""
        host = url.host.lower().rstrip(".")

        if url.scheme not in {"http", "https"}:
            raise PolicyError(f"unsupported scheme {url.scheme!r}; only http/https")

        # 1. explicit deny list wins over everything
        if self._matches(host, self.sec.deny_hosts):
            raise PolicyError(f"host {host!r} is in deny_hosts")

        # 2. scheme gate
        if url.scheme == "http" and not self.defaults.allow_http:
            raise PolicyError("plain http is disabled (allow_http=false)")

        # 3. method gate. A call that does not name a target still obeys the
        #    limits of every target that covers the address.
        method = method.upper()
        for tgt in [target] if target else self.targets_at(url) or [None]:
            allowed = self.permitted_methods(tgt.allowed_methods if tgt else None)
            if method not in allowed:
                where = f" on target {tgt.name!r}" if tgt else ""
                raise PolicyError(
                    f"method {method} not permitted{where} (allowed: {sorted(allowed)})"
                )

        # 4. address classification
        decision = await self._classify(host, url.port)
        if not decision.allowed:
            raise PolicyError(decision.reason)

    # -- internals ------------------------------------------------------------

    @staticmethod
    def _matches(host: str, patterns: list[str]) -> bool:
        return any(fnmatch.fnmatchcase(host, pat.lower()) for pat in patterns)

    async def _classify(self, host: str, port: int | None) -> Decision:
        if not host:
            return Decision(False, "missing host")

        # explicit allow list short-circuits to allow
        if self._matches(host, self.sec.allow_hosts):
            return Decision(True, "host in allow_hosts")

        try:
            return self._classify_ip(ipaddress.ip_address(host))
        except ValueError:
            pass

        decision = self._classify_hostname(host)
        if not decision.allowed:
            return decision

        # A name can point anywhere, and "2852039166" is an address too: look at
        # what it resolves to. If it does not resolve, the request itself will
        # report that.
        for ip in await self._resolve(host, port):
            by_ip = self._classify_ip(ip)
            if not by_ip.allowed:
                return Decision(False, f"{host!r} resolves to a blocked address: {by_ip.reason}")
        return decision

    @staticmethod
    async def _resolve(host: str, port: int | None) -> list[ipaddress._BaseAddress]:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, port, type=socket.SOCK_STREAM
            )
        except OSError:
            return []
        return [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]

    def _classify_ip(self, ip: ipaddress._BaseAddress) -> Decision:
        ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:169.254.169.254
        for net in _METADATA_NETS:
            if ip in net:
                if self.sec.allow_metadata:
                    return Decision(True, "metadata allowed by policy")
                return Decision(
                    False,
                    f"{ip} is a link-local/metadata address (blocked; "
                    "set security.allow_metadata=true to override)",
                )
        if ip.is_loopback:
            return (
                Decision(True, "loopback allowed")
                if self.sec.allow_loopback
                else Decision(False, f"loopback {ip} blocked (allow_loopback=false)")
            )
        if ip.is_private:
            return (
                Decision(True, "private allowed")
                if self.sec.allow_private
                else Decision(False, f"private {ip} blocked (allow_private=false)")
            )
        # public IP
        return Decision(True, "public address allowed")

    def _classify_hostname(self, host: str) -> Decision:
        is_lanish = (
            "." not in host  # bare hostname, e.g. "prometheus"
            or host.endswith(_LAN_SUFFIXES)
        )
        if is_lanish and host != "localhost":  # localhost: decided by its address
            return (
                Decision(True, "LAN hostname allowed")
                if self.sec.allow_private
                else Decision(
                    False, f"LAN hostname {host!r} blocked (allow_private=false)"
                )
            )
        # public DNS name
        return Decision(True, "public hostname allowed")
