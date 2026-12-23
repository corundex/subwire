"""The request engine: take tool arguments + config, perform the HTTP call,
and shape a structured, size-capped result for the model.

Precedence for every setting is: explicit argument > target value > global
default. TLS `verify` is resolved here and passed per-request to httpx, which is
the whole reason this server can keep strict verification for public hosts while
skipping it for one self-signed internal box.
"""

from __future__ import annotations

import json
import re
import ssl
import sys
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import certifi
import httpx

from .auth import AuthError, OAuth2, resolve_auth
from .cache import Cache
from .config import ClientConfig, Config, Target
from .metrics import Metrics
from .security import PolicyError, SecurityPolicy, origin
from .shape import ShapeError, dumps, fit, select as pick

# Response headers shown to the model. The first group only matters when something
# needs attention; `verbose` shows both.
_USEFUL_HEADERS = {"location", "retry-after", "www-authenticate", "x-ratelimit-remaining"}
_VERBOSE_HEADERS = _USEFUL_HEADERS | {
    "content-type", "content-length", "server", "date", "cache-control", "x-ratelimit-limit",
}

# Header names whose values never belong in the model's context.
_SECRET_HEADER = re.compile(r"auth|token|key|secret|cookie|password", re.I)

_MAX_REDIRECTS = 10

# Stop reading a body here, whatever max_bytes says: protects the server's memory.
_MAX_DOWNLOAD_BYTES = 20_000_000


_ANSI = re.compile(rb"\x1b\[[0-9;]*[A-Za-z]")


def _docker_log(raw: bytes) -> bytes:
    """Docker sends logs in frames: 1 byte stream, 3 zero bytes, 4 bytes length, text."""
    parts, at = [], 0
    while at + 8 <= len(raw):
        end = at + 8 + int.from_bytes(raw[at + 4 : at + 8], "big")
        parts.append(raw[at + 8 : end])
        at = end
    return _ANSI.sub(b"", b"".join(parts))  # colours cost tokens and say nothing


def _is_https_upgrade(old: httpx.URL, new: httpx.URL) -> bool:
    """http://host -> https://host on the default ports."""
    (s1, h1, p1), (s2, h2, p2) = origin(old), origin(new)
    return (s1, p1, s2, p2) == ("http", 80, "https", 443) and h1 == h2


@dataclass
class Fetched:
    """A finished response, before it is made small for the model."""

    status: int
    headers: dict[str, str]
    text: str
    size: int  # bytes received
    cut: bool  # download stopped at _MAX_DOWNLOAD_BYTES
    binary: bool
    method: str
    url: str
    redirected: bool
    elapsed_ms: float
    sent_headers: dict[str, str]


@dataclass
class RequestError(Exception):
    message: str

    def __str__(self) -> str:  # pragma: no cover
        return self.message


class BlockedError(RequestError):
    """Refused by the security policy, nothing was sent."""


class HttpClient:
    def __init__(self, config: Config):
        self.cfg = config
        self.policy = SecurityPolicy(config)
        # Merged-trust SSLContexts, cached per CA-bundle path. Built lazily
        # in _resolve_verify so we don't re-parse certifi (~150 certs) on
        # every request.
        self._ssl_cache: dict[str, ssl.SSLContext] = {}
        self.cache = Cache()
        self.oauth2 = OAuth2()
        self.metrics = Metrics()
        self._recent: dict[str, deque[float]] = defaultdict(deque)

    def _resolve_target(self, name: str | None) -> Target | None:
        if name is None:
            return None
        target = self.cfg.targets.get(name)
        if target is None:
            known = ", ".join(sorted(self.cfg.targets)) or "(none configured)"
            raise RequestError(
                f"unknown target {name!r}. Configured targets: {known}"
            )
        return target

    @staticmethod
    def _build_url(target: Target | None, url: str) -> httpx.URL:
        try:
            if target is None:
                return httpx.URL(url)
            if not target.base_url:
                if target.auth.type != "none":
                    raise RequestError(
                        f"target {target.name!r} has auth but no base_url, so its "
                        "credentials could go to any host; add a base_url"
                    )
                return httpx.URL(url)
            base = target.base_url
            if not base.endswith("/"):
                base += "/"
            if not url.lower().startswith(("http://", "https://")):
                url = urljoin(base, url.lstrip("/"))
            final = httpx.URL(url)
            # A target's credentials and method rules belong to its own origin.
            if origin(final) != origin(httpx.URL(base)):
                raise RequestError(
                    f"url {url!r} is outside target {target.name!r} "
                    f"({target.base_url}). Use a relative path, or call it "
                    "without a target."
                )
            return final
        except httpx.InvalidURL as exc:
            raise RequestError(f"invalid url {url!r}: {exc}") from exc

    def _resolve_verify(
        self, target: Target | None, verify_arg: bool | str | None
    ) -> bool | str | ssl.SSLContext:
        if verify_arg is not None:
            if verify_arg is not True and target and target.auth.type != "none":
                raise RequestError(
                    f"target {target.name!r} sends credentials, so TLS "
                    "verification can only be relaxed in its config"
                )
            verify = verify_arg
        elif target is not None and target.verify is not None:
            verify = target.verify
        else:
            verify = self.cfg.defaults.verify

        # bool stays bool (True = system trust only; False = no verification).
        if isinstance(verify, bool):
            return verify

        # CA-bundle path: fail early and clearly if the file is missing,
        # then return a merged trust store that combines certifi's public
        # roots with the internal CA. Without the merge, pointing `verify`
        # at a homelab CA bundle silently REPLACES httpx's default trust
        # store, so every public HTTPS call (api.github.com, etc.) fails
        # with an opaque "unable to get local issuer certificate" error.
        if isinstance(verify, str):
            if not Path(verify).is_file():
                raise RequestError(
                    f"TLS verify is set to CA bundle {verify!r}, but that file "
                    "does not exist (check the path, or the volume mount if "
                    "running in Docker)"
                )
            ctx = self._ssl_cache.get(verify)
            if ctx is None:
                ctx = ssl.create_default_context(cafile=certifi.where())
                ctx.load_verify_locations(cafile=verify)
                self._ssl_cache[verify] = ctx
            return ctx

        return verify

    async def request(
        self,
        *,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        body: str | None = None,
        target: str | None = None,
        select: str | None = None,
        fresh: bool = False,
        verbose: bool = False,
        timeout: float | None = None,
        verify: bool | str | None = None,
        max_bytes: int | None = None,
        caller: ClientConfig | None = None,
    ) -> dict[str, Any]:
        """Make a request and return the result, small enough for the model."""
        got, cached = await self.call(
            url=url, method=method, headers=headers, params=params, json_body=json_body,
            body=body, target=target, fresh=fresh, timeout=timeout, verify=verify,
            caller=caller, as_client=caller.name if caller else None,
        )
        result = self._shape(
            got,
            select=select,
            verbose=verbose,
            max_bytes=max_bytes if max_bytes is not None else self.cfg.defaults.max_response_bytes,
            cached=cached,
        )
        self.metrics.sizes(target or "none", 0 if cached else got.size, len(dumps(result).encode()))
        return result

    async def call(
        self,
        *,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        body: str | None = None,
        target: str | None = None,
        fresh: bool = False,
        timeout: float | None = None,
        verify: bool | str | None = None,
        caller: ClientConfig | None = None,  # whose limits apply
        as_client: str | None = None,  # who is named in the log
        macro: str | None = None,
    ) -> tuple[Fetched, bool]:
        """Limits, cache, request, metrics and audit log. Returns (response, cached)."""
        method = method.upper()
        label = target if target in self.cfg.targets else "none"
        started = time.monotonic()

        def record(result: str) -> None:
            self.metrics.add("subwire_requests_total", target=label, client=as_client or "none", result=result)
            self._audit(
                client=as_client, macro=macro, target=target, method=method,
                url=url.split("?")[0].split("@")[-1],  # no query, no user:password
                result=result, ms=round((time.monotonic() - started) * 1000),
            )

        try:
            if caller:
                self._check_caller(caller, target, method)
            tgt = self._resolve_target(target)
            ttl = tgt.cache_ttl if tgt and tgt.cache_ttl is not None else self.cfg.defaults.cache_ttl
            key = None
            if ttl > 0 and method == "GET" and body is None and json_body is None:
                key = dumps([target, url, params, headers, verify])
                if not fresh and (hit := self.cache.get(key)):
                    self.metrics.add("subwire_cache_hits_total", target=label)
                    record("cached")
                    return hit, True
            if tgt and tgt.rate_limit is not None:
                self._check_rate(tgt)
            got = await self._fetch(tgt, url, method, headers, params, json_body, body, timeout, verify)
        except BlockedError:
            record("blocked")
            raise
        except RequestError:
            record("error")
            raise
        finally:
            # Also after an error: the change may have happened before the timeout.
            if method not in {"GET", "HEAD", "OPTIONS"}:
                self.cache.forget(target)

        record(str(got.status))
        self.metrics.add("subwire_request_seconds_total", got.elapsed_ms / 1000, target=label)
        if key and 200 <= got.status < 300 and not got.cut:
            self.cache.put(key, target, got, ttl)
        return got, False

    @staticmethod
    def _check_caller(caller: ClientConfig, target: str | None, method: str) -> None:
        if caller.targets is not None and target not in caller.targets:
            allowed = ", ".join(caller.targets) or "none"
            raise BlockedError(
                f"blocked by security policy: client {caller.name!r} may only use these targets: {allowed}"
            )
        if caller.read_only and method not in {"GET", "HEAD", "OPTIONS"}:
            raise BlockedError(f"blocked by security policy: client {caller.name!r} is read-only")

    def _check_rate(self, tgt: Target) -> None:
        recent, now = self._recent[tgt.name], time.monotonic()
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if len(recent) >= tgt.rate_limit:
            wait = f"; try again in {int(recent[0] + 60 - now) + 1}s" if recent else ""
            raise BlockedError(f"target {tgt.name!r} allows {tgt.rate_limit} requests per minute{wait}")
        recent.append(now)

    def _audit(self, **entry: Any) -> None:
        where = self.cfg.defaults.audit_log
        if not where:
            return
        line = dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **{k: v for k, v in entry.items() if v is not None}})
        if where == "stderr":
            print(f"subwire audit: {line}", file=sys.stderr, flush=True)
        else:
            with open(where, "a", encoding="utf-8") as log:
                log.write(line + "\n")

    async def _fetch(
        self,
        tgt: Target | None,
        url: str,
        method: str,
        headers: dict[str, str] | None,
        params: dict[str, Any] | None,
        json_body: Any | None,
        body: str | None,
        timeout: float | None,
        verify: bool | str | None,
    ) -> Fetched:
        current = self._build_url(tgt, url)
        if params:
            current = current.copy_merge_params(params)

        # Merge headers: target defaults < explicit args < auth
        merged = httpx.Headers(tgt.headers if tgt else {})
        merged.update(headers or {})
        secrets: set[str] = set()
        private = {"authorization", "proxy-authorization", "cookie"}
        if tgt:
            try:
                if tgt.auth.type == "oauth2":
                    # Nothing leaves, not even for a token, if the call itself is refused
                    await self.policy.check(current, method, tgt)
                    auth_headers, secrets = await self.oauth2.resolve(
                        tgt.auth, self._resolve_verify(tgt, None), tgt.timeout or self.cfg.defaults.timeout
                    )
                else:
                    auth_headers, secrets = resolve_auth(tgt.auth)
            except PolicyError as exc:
                raise BlockedError(f"blocked by security policy: {exc}") from exc
            except AuthError as exc:
                raise RequestError(f"auth error for target {tgt.name!r}: {exc}")
            merged.update(auth_headers)
            private |= {k.lower() for k in (*tgt.headers, *auth_headers)}

        content: bytes | None = None
        if json_body is not None:
            content = json.dumps(json_body).encode()
            merged.setdefault("content-type", "application/json")
        elif body is not None:
            content = body.encode()

        eff_timeout = (
            timeout
            if timeout is not None
            else (tgt.timeout if tgt and tgt.timeout else self.cfg.defaults.timeout)
        )

        sent, first = dict(merged), current
        started = time.monotonic()
        # Redirects are followed by hand, so that every hop passes the policy and
        # a target's credentials never travel to another origin.
        for _ in range(_MAX_REDIRECTS + 1):
            try:
                await self.policy.check(current, method, tgt)
            except PolicyError as exc:
                raise BlockedError(f"blocked by security policy: {exc}") from exc

            try:
                async with httpx.AsyncClient(
                    verify=self._resolve_verify(tgt, verify), timeout=eff_timeout
                ) as client:
                    async with client.stream(
                        method, current, headers=merged, content=content
                    ) as resp:
                        follow = self.cfg.defaults.follow_redirects and resp.next_request
                        raw, cut = (b"", False) if follow else await self._read(resp)
            except httpx.ConnectError as exc:
                raise RequestError(f"connection failed to {current}: {exc}")
            except httpx.TimeoutException:
                raise RequestError(f"request to {current} timed out after {eff_timeout}s")
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise RequestError(f"http error calling {current}: {exc}")

            if not follow:
                break
            nxt = resp.next_request
            if nxt.method != method:  # e.g. POST answered with 303: continue as GET
                method, content = nxt.method, None
                merged.pop("content-type", None)
            if origin(nxt.url) != origin(current) and not _is_https_upgrade(current, nxt.url):
                for name in private:
                    merged.pop(name, None)
                tgt = None
            merged.pop("host", None)
            current = nxt.url
        else:
            raise RequestError(f"too many redirects (more than {_MAX_REDIRECTS})")

        if resp.status_code == 401:
            for secret in secrets:
                self.oauth2.forget(secret)

        def hide(text: str) -> str:
            # A service may echo what it received: keep secrets out of the reply.
            for secret in secrets:
                text = text.replace(secret, "<redacted>")
            return text

        size = len(raw)
        if "docker.multiplexed-stream" in resp.headers.get("content-type", ""):
            raw = _docker_log(raw)
        binary = b"\0" in raw[:1000]
        try:
            text = "" if binary else raw.decode(resp.encoding or "utf-8", errors="replace")
        except LookupError:  # unknown charset name
            text = raw.decode("utf-8", errors="replace")

        return Fetched(
            status=resp.status_code,
            headers={k: hide(v) for k, v in resp.headers.items() if k.lower() in _VERBOSE_HEADERS},
            text=hide(text),
            size=size,
            cut=cut,
            binary=binary,
            method=method,
            url=hide(str(current)),
            redirected=current != first,
            elapsed_ms=round((time.monotonic() - started) * 1000, 1),
            sent_headers={k: ("<redacted>" if _SECRET_HEADER.search(k) else hide(v)) for k, v in sent.items()},
        )

    @staticmethod
    async def _read(resp: httpx.Response) -> tuple[bytes, bool]:
        """Read the body, but never more than _MAX_DOWNLOAD_BYTES."""
        chunks, size = [], 0
        async for chunk in resp.aiter_bytes():
            chunks.append(chunk)
            size += len(chunk)
            if size > _MAX_DOWNLOAD_BYTES:
                return b"".join(chunks)[:_MAX_DOWNLOAD_BYTES], True
        return b"".join(chunks), False

    @staticmethod
    def parse(got: Fetched) -> tuple[Any, bool]:
        """(body, is it JSON)"""
        ctype = got.headers.get("content-type", "")
        if got.binary:
            return f"<binary, {got.size} bytes, {ctype or 'unknown type'}>", False
        if not got.cut and ("json" in ctype.lower() or got.text.lstrip()[:1] in ("{", "[")):
            try:
                return json.loads(got.text), True
            except ValueError:
                pass
        return got.text, False

    def _shape(
        self, got: Fetched, *, select: str | None, verbose: bool, max_bytes: int, cached: bool
    ) -> dict[str, Any]:
        ctype = got.headers.get("content-type", "")
        note = None
        body, is_json = self.parse(got)

        # A select that fails is reported next to the status, never as a failed
        # request: the call was made, and repeating a POST could do harm.
        problem = None
        if select and 200 <= got.status < 300:  # an error answer is shown whole
            if not is_json:
                problem = f"select needs a JSON response, this is {ctype or 'not JSON'}"
            else:
                try:
                    body = pick(body, select)
                except ShapeError as exc:
                    problem, body = str(exc), None
        if is_json:
            body, note = fit(body, max_bytes, self.cfg.defaults.tables)
        elif len(got.text.encode()) > max_bytes or got.cut:
            body = got.text.encode()[:max_bytes].decode("utf-8", errors="ignore")
            note = f"first {len(body.encode())} of {got.size}{'+' if got.cut else ''} bytes"

        result: dict[str, Any] = {"status": got.status}
        if verbose:
            result["request"] = {"method": got.method, "url": got.url, "headers": got.sent_headers}
            result["headers"] = got.headers
        else:
            if got.redirected:
                result["url"] = got.url
            if useful := {k: v for k, v in got.headers.items() if k in _USEFUL_HEADERS and (k != "x-ratelimit-remaining" or v in {"0", "1", "2", "3", "4", "5"})}:
                result["headers"] = useful
            if not is_json and got.text and "text/plain" not in ctype:
                result["type"] = ctype.split(";")[0]
        result["ms"] = 0 if cached else round(got.elapsed_ms)
        if cached:
            result["cached"] = True
        if note:
            result["truncated"] = note
        if problem:
            result["select_error"] = problem
        if problem is None or body is not None:
            result["body"] = body
        return result
