"""subwire MCP server.

Defines two tools — `http_request` and `list_targets` — over a FastMCP app, and
chooses the transport (stdio or streamable-http) at runtime. The same code path
serves Claude Desktop over stdio and a standalone/Docker HTTP deployment.
"""

from __future__ import annotations

import argparse
import hmac
import os
import sys
from typing import Any

import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from .client import HttpClient, RequestError
from .config import ClientConfig, Config, ConfigError, ensure_config_exists, load_config
from .macros import run
from .shape import dumps

# The instructions and tool descriptions are sent to the model in every session,
# so each sentence here has to be worth its tokens.
_INSTRUCTIONS = """\
HTTP client for homelab and external APIs. Call `list_targets` first to see the
named targets. For large JSON answers pass `select` to get only what you need.
In a body, {"same","columns","rows"} is a compact table: "same" applies to all rows.
"""


_LOCAL_HOSTS = [h + p for h in ("127.0.0.1", "localhost", "[::1]") for p in ("", ":*")]


def find_client(config: Config, authorization: str | None) -> ClientConfig | None:
    """The client whose token is in an "Authorization: Bearer ..." header."""
    scheme, _, token = (authorization or "").partition(" ")
    found = None
    if scheme.lower() == "bearer":
        for client in config.clients.values():
            if hmac.compare_digest(client.token.encode(), token.strip().encode()):
                found = client
    return found


class RequireToken:
    """ASGI middleware: with `clients` configured, /mcp needs a valid token."""

    def __init__(self, app: Any, config: Config):
        self.app, self.config = app, config

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"] not in {"/healthz", "/metrics"}:
            if find_client(self.config, Request(scope).headers.get("authorization")) is None:
                refuse = PlainTextResponse("missing or wrong token\n", 401, {"WWW-Authenticate": "Bearer"})
                return await refuse(scope, receive, send)
        await self.app(scope, receive, send)


def build_app(config: Config) -> tuple[FastMCP, HttpClient]:
    mcp = FastMCP("subwire", instructions=_INSTRUCTIONS)
    client = HttpClient(config)

    def caller(ctx: Context) -> ClientConfig | None:
        """Who is asking. Read from every request, not remembered per session."""
        if not config.clients:
            return None
        request = ctx.request_context.request
        if request is None:  # stdio: started by the user on this machine
            return None
        found = find_client(config, request.headers.get("authorization"))
        if found is None:
            raise PermissionError("missing or wrong token")
        return found

    @mcp.tool(structured_output=False)
    async def http_request(
        ctx: Context,
        url: str,
        method: str = "GET",
        target: str | None = None,
        params: dict[str, Any] | None = None,
        select: str | None = None,
        json_body: Any | None = None,
        body: str | None = None,
        headers: dict[str, str] | None = None,
        fresh: bool = False,
        verbose: bool = False,
        max_bytes: int | None = None,
        timeout: float | None = None,
        verify: bool | str | None = None,
    ) -> str:
        """Make an HTTP request.

        url: path on the target, or an absolute URL without a target.
        select: JMESPath, applied to the JSON answer, e.g. "items[].{name:name,cpu:usage.cpu}".
        body: raw text; use json_body for JSON.
        fresh: skip the cache.
        verbose: also return request and response headers.
        verify: TLS check: true, false or a CA file.
        """
        try:
            result = await client.request(
                url=url,
                method=method,
                headers=headers,
                params=params,
                json_body=json_body,
                body=body,
                target=target,
                select=select,
                fresh=fresh,
                verbose=verbose,
                timeout=timeout,
                verify=verify,
                max_bytes=max_bytes,
                caller=caller(ctx),
            )
            return dumps(result)
        except RequestError as exc:
            return dumps({"error": str(exc)})

    @mcp.tool(structured_output=False)
    async def list_targets(ctx: Context, name: str | None = None) -> str:
        """List the configured targets. With a name: all settings of that target."""
        who = caller(ctx)
        visible = {k: t for k, t in config.targets.items() if not who or who.targets is None or k in who.targets}
        if name is not None:
            t = visible.get(name)
            if t is None:
                return dumps({"error": f"unknown target {name!r}", "targets": sorted(visible)})
            return dumps({
                "base_url": t.base_url,
                "description": t.description,
                "allowed_methods": sorted(client.policy.permitted_methods(t.allowed_methods)),
                "verify": config.defaults.verify if t.verify is None else t.verify,
                "auth": t.auth.type,
                "headers": sorted(t.headers),
                "cache_ttl": config.defaults.cache_ttl if t.cache_ttl is None else t.cache_ttl,
                "rate_limit": t.rate_limit,
            })
        targets = {}
        for key, t in visible.items():
            line = t.description or t.base_url or ""
            if t.allowed_methods:
                line += f" [{', '.join(t.allowed_methods)} only]"
            targets[key] = line
        result: dict[str, Any] = {"targets": targets}
        macros = {k: m for k, m in config.macros.items() if not who or who.macros is None or k in who.macros}
        if macros:
            result["macros"] = {
                k: m.description + (f" (inputs: {', '.join(f'{n}: {t}' if t else n for n, t in m.inputs.items())})" if m.inputs else "")
                for k, m in macros.items()
            }
        result["other_urls"] = "not allowed" if who and who.targets is not None else "allowed"
        if config.defaults.read_only or (who and who.read_only):
            result["read_only"] = True
        if config.security.deny_hosts:
            result["denied_hosts"] = config.security.deny_hosts
        result["since_start"] = client.metrics.summary()
        return dumps(result)

    if config.macros:  # otherwise the model would pay for a tool it cannot use

        @mcp.tool(structured_output=False)
        async def run_macro(ctx: Context, name: str, inputs: dict[str, Any] | None = None) -> str:
            """Run a macro from list_targets: several requests in one call."""
            macro = config.macros.get(name)
            if macro is None:
                return dumps({"error": f"unknown macro {name!r}"})
            try:
                return dumps(await run(client, macro, inputs or {}, caller(ctx)))
            except RequestError as exc:
                return dumps({"error": str(exc)})

    @mcp.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(_: Request) -> Response:
        return PlainTextResponse("ok\n")

    if config.defaults.metrics:

        @mcp.custom_route("/metrics", methods=["GET"], include_in_schema=False)
        async def metrics(_: Request) -> Response:
            return PlainTextResponse(client.metrics.render(), media_type="text/plain; version=0.0.4")

    return mcp, client


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="subwire",
        description="A configurable HTTP/REST MCP server for homelab and beyond.",
    )
    parser.add_argument(
        "-c",
        "--config",
        default=os.getenv("SUBWIRE_CONFIG"),
        help=(
            "Path to YAML config (or set SUBWIRE_CONFIG). Optional — defaults "
            "to ./config.yaml, which is auto-created from the bundled example "
            "on first run so a fresh install has working demo targets."
        ),
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="Run as a streamable-HTTP server instead of stdio.",
    )
    parser.add_argument("--host", default=os.getenv("SUBWIRE_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.getenv("SUBWIRE_PORT", "8080"))
    )
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=None,
        metavar="HOST",
        help=(
            "Host header value to accept for the streamable-HTTP transport "
            "(repeatable). Supports 'host:*' port-wildcard. Required for LAN "
            "deploys reached by hostname; otherwise the MCP SDK rejects them "
            "with 421 Misdirected Request."
        ),
    )
    parser.add_argument(
        "--disable-dns-rebinding-protection",
        action="store_true",
        default=False,
        help=(
            "Disable the streamable-HTTP transport's Host/Origin allowlist "
            "entirely. Use only for trusted LAN deployments."
        ),
    )
    args = parser.parse_args(argv)

    # Resolve the config path with a sensible default, then seed it from the
    # bundled example if missing. Order: explicit --config > SUBWIRE_CONFIG
    # > ./config.yaml. Auto-seeding means a fresh install / fresh container
    # always has a working starting point (public demo targets), instead of
    # silently starting with zero targets and the user wondering why.
    config_path = args.config or "config.yaml"
    config_path = ensure_config_exists(config_path)

    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"subwire: configuration error: {exc}", file=sys.stderr)
        print(
            "subwire: check your config file, or run without --config to start "
            "with no targets.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    mcp, _ = build_app(config)

    if args.http:
        mcp.settings.host = args.host
        mcp.settings.port = args.port

        # Effective transport security: CLI flags override config.
        allowed_hosts = list(config.defaults.allowed_hosts)
        if args.allowed_host:
            allowed_hosts.extend(args.allowed_host)
        disable_protection = (
            args.disable_dns_rebinding_protection
            or config.defaults.disable_dns_rebinding_protection
        )
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=not disable_protection,
            # This machine itself is always welcome.
            allowed_hosts=[*allowed_hosts, *_LOCAL_HOSTS],
            allowed_origins=[f"http://{h}" for h in _LOCAL_HOSTS],
        )

        print(
            f"subwire: HTTP server on http://{args.host}:{args.port}  "
            f"(MCP endpoint: /mcp) — {len(config.targets)} target(s) configured",
            file=sys.stderr,
        )
        if disable_protection:
            print(
                "subwire: DNS-rebinding protection DISABLED — accepting any "
                "Host header. Use only on a trusted network.",
                file=sys.stderr,
            )
        elif args.host in {"0.0.0.0", "::"} and not allowed_hosts:
            # The SDK default allowlist is localhost-only, so binding to all
            # interfaces and reaching the server by hostname will return 421.
            # Surface the cause at startup rather than letting the user chase
            # cryptic "Invalid Host header" lines.
            print(
                "subwire: WARNING — bound to all interfaces but no "
                "defaults.allowed_hosts configured. Clients reaching this "
                "server by hostname (e.g. subwire.home.lan) will get 421 "
                "Misdirected Request. Add the hostnames to "
                "defaults.allowed_hosts in config.yaml, pass --allowed-host, "
                "or use --disable-dns-rebinding-protection.",
                file=sys.stderr,
            )
        app = mcp.streamable_http_app()
        if config.clients:
            app = RequireToken(app, config)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
