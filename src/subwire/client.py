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
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import certifi
import httpx

from .auth import AuthError, resolve_auth
from .config import Config, Target
from .security import PolicyError, SecurityPolicy, origin

# Response headers worth surfacing to the model; the rest are noise.
_INTERESTING_HEADERS = {
    "content-type",
    "content-length",
    "location",
    "server",
    "date",
    "cache-control",
    "x-ratelimit-remaining",
    "x-ratelimit-limit",
    "retry-after",
    "www-authenticate",
}

# Header names whose values never belong in the model's context.
_SECRET_HEADER = re.compile(r"auth|token|key|secret|cookie|password", re.I)

_MAX_REDIRECTS = 10

# Stop reading a body here, whatever max_bytes says: protects the server's memory.
_MAX_DOWNLOAD_BYTES = 20_000_000


def _is_https_upgrade(old: httpx.URL, new: httpx.URL) -> bool:
    """http://host -> https://host on the default ports."""
    (s1, h1, p1), (s2, h2, p2) = origin(old), origin(new)
    return (s1, p1, s2, p2) == ("http", 80, "https", 443) and h1 == h2


@dataclass
class RequestError(Exception):
    message: str

    def __str__(self) -> str:  # pragma: no cover
        return self.message


class HttpClient:
    def __init__(self, config: Config):
        self.cfg = config
        self.policy = SecurityPolicy(config)
        # Merged-trust SSLContexts, cached per CA-bundle path. Built lazily
        # in _resolve_verify so we don't re-parse certifi (~150 certs) on
        # every request.
        self._ssl_cache: dict[str, ssl.SSLContext] = {}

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
        timeout: float | None = None,
        verify: bool | str | None = None,
        max_bytes: int | None = None,
    ) -> dict[str, Any]:
        tgt = self._resolve_target(target)
        method = method.upper()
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
                auth_headers, secrets = resolve_auth(tgt.auth)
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
        eff_max = max_bytes if max_bytes is not None else self.cfg.defaults.max_response_bytes

        sent = dict(merged)
        started = time.monotonic()
        # Redirects are followed by hand, so that every hop passes the policy and
        # a target's credentials never travel to another origin.
        for _ in range(_MAX_REDIRECTS + 1):
            try:
                await self.policy.check(current, method, tgt)
            except PolicyError as exc:
                raise RequestError(f"blocked by security policy: {exc}") from exc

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
        elapsed_ms = round((time.monotonic() - started) * 1000, 1)

        return self._shape(
            resp=resp,
            raw=raw,
            cut=cut,
            method=method,
            final_url=str(current),
            elapsed_ms=elapsed_ms,
            max_bytes=eff_max,
            secrets=secrets,
            sent_headers=sent,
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
    def _shape(
        *,
        resp: httpx.Response,
        raw: bytes,
        cut: bool,
        method: str,
        final_url: str,
        elapsed_ms: float,
        max_bytes: int,
        secrets: set[str],
        sent_headers: dict[str, str],
    ) -> dict[str, Any]:
        def hide(text: str) -> str:
            # A service may echo what it received: keep secrets out of the reply.
            for secret in secrets:
                text = text.replace(secret, "<redacted>")
            return text

        try:
            text = raw.decode(resp.encoding or "utf-8", errors="replace")
        except LookupError:  # unknown charset name
            text = raw.decode("utf-8", errors="replace")
        text = hide(text)
        truncated = cut
        if len(text.encode()) > max_bytes:
            text = text.encode()[:max_bytes].decode("utf-8", errors="ignore")
            truncated = True

        # Try to parse JSON bodies into structured data for the model.
        parsed: Any = text
        ctype = resp.headers.get("content-type", "")
        if "json" in ctype.lower() and not truncated:
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                parsed = text

        echo_headers = {
            k: ("<redacted>" if _SECRET_HEADER.search(k) else hide(v))
            for k, v in sent_headers.items()
        }
        resp_headers = {
            k: hide(v) for k, v in resp.headers.items() if k.lower() in _INTERESTING_HEADERS
        }

        return {
            "request": {
                "method": method,
                "url": hide(final_url),
                "headers": echo_headers,
            },
            "status": resp.status_code,
            "ok": resp.is_success,
            "elapsed_ms": elapsed_ms,
            "headers": resp_headers,
            "body": parsed,
            "truncated": truncated,
        }
